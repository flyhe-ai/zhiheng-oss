"""Read direct, static SQL lineage from one locally available Git commit.

All facts describe committed SQL syntax. They do not certify deployed SQL,
physical schemas, business identity, relationship cardinality or data quality.
The adapter never reads SQL from a working tree or executes SQL.
"""
import bisect
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from sqlglot import __version__ as SQLGLOT_VERSION, exp, parse, tokenize
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.tokens import TokenType

from .kb.service import Problem

REF = 'refs/remotes/origin/master'
DIRECTORIES = ('DWD_EC', 'DWS_EC', 'ADS_EC', 'DIM_EC')
SCHEMAS = frozenset(directory.lower() for directory in DIRECTORIES)
TABLE_NAME = re.compile(r'[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*\Z', re.ASCII)
TEST_NAME = re.compile(r'(?:^|[_-])(?:test|tests|testing)\d*(?:[_-]|$)', re.IGNORECASE)
HISTORICAL_COPY = re.compile(r'(?:^|[_-])(?:copy|backup|bak|archive|history|old)\d*$', re.IGNORECASE)
MAX_FILES = 2500
MAX_FILE_BYTES = 2_000_000
MAX_TOTAL_BYTES = 32_000_000
MAX_OBSERVATIONS = 6000
MAX_DIAGNOSTICS = 2500
MAX_EXPRESSION_CHARS = 4000


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def _identifier(table):
    if not isinstance(table, exp.Table) or not isinstance(table.this, exp.Identifier):
        return None
    # Do not collapse catalog-qualified names or invent a schema for an alias.
    if table.catalog or not isinstance(table.args.get('db'), exp.Identifier):
        return None
    value = f'{table.db}.{table.name}'.lower()
    return value if TABLE_NAME.fullmatch(value) and not any(_excluded_name(part) for part in (table.db, table.name)) else None


def _excluded_name(value):
    return bool(TEST_NAME.search(value) or HISTORICAL_COPY.search(value))


def _target(statement):
    node = statement.this
    if isinstance(node, exp.Schema):
        node = node.this
    return node if isinstance(node, exp.Table) else None


def _statement_chunks(text):
    # Token boundaries, not regex splitting: quoted strings/comments can contain ';'.
    start = None
    end = None
    for token in tokenize(text, read='spark'):
        if token.token_type == TokenType.SEMICOLON:
            if start is not None:
                yield start, token.end + 1
            start = end = None
        else:
            if start is None:
                start = token.start
            end = token.end + 1
    if start is not None:
        yield start, end


def _location(node, statement_start, statement_end, newlines):
    """Return exact source-line span where AST tokens carry positions.

    Expressions such as NULL do not always carry positions. In that case cite
    the entire originating statement and explicitly label the wider locator.
    """
    positions = [child.meta for child in node.walk()
                 if isinstance(child.meta.get('start'), int) and isinstance(child.meta.get('end'), int)] if node is not None else []
    if positions:
        start = statement_start + min(p['start'] for p in positions)
        end = statement_start + max(p['end'] for p in positions)
        if statement_start <= start <= end < statement_end:
            return {'start_line': bisect.bisect_left(newlines, start) + 1,
                    'end_line': bisect.bisect_left(newlines, end) + 1,
                    'start_char': start, 'end_char': end + 1, 'locator_kind': 'ast_token_span'}
    return {'start_line': bisect.bisect_left(newlines, statement_start) + 1,
            'end_line': bisect.bisect_left(newlines, statement_end - 1) + 1,
            'start_char': statement_start, 'end_char': statement_end, 'locator_kind': 'statement_span'}


def _expr_text(node):
    if node is None:
        return None
    value = node.sql(dialect='spark', comments=False)
    return value if len(value) <= MAX_EXPRESSION_CHARS else None


def _reachable_scopes(query):
    scopes = traverse_scope(query)
    root = next((scope for scope in scopes if scope.expression is query), None)
    # Traverse only selected derived tables / CTEs, scalar queries and UNION
    # branches. An unused CTE is not a source of the outer write.
    stack, reached = [root] if root else [], set()
    while stack:
        scope = stack.pop()
        if id(scope) in reached:
            continue
        reached.add(id(scope))
        stack.extend(source for _, source in scope.selected_sources.values() if isinstance(source, Scope))
        stack.extend(scope.subquery_scopes)
        stack.extend(scope.set_operation_scopes)
        stack.extend(scope.udtf_scopes)
    return [scope for scope in scopes if id(scope) in reached]


def _binding(scope, column):
    """Only identify physical references explicitly qualified in this scope.

    Do not infer unqualified columns, correlated references or projection
    identity through derived tables. A named reference still does not prove
    that the physical column exists in a running warehouse.
    """
    ref = {'column': column.name, 'qualifier': column.table or None,
           'source_table': None, 'status': 'unresolved'}
    if column.is_star or column.catalog or column.db or not column.table:
        return ref
    candidates = [source for alias, (_, source) in scope.selected_sources.items()
                  if alias.lower() == column.table.lower()]
    if len(candidates) == 1:
        if name := _identifier(candidates[0]):
            ref.update(source_table=name, status='explicit_qualified_reference')
        elif isinstance(candidates[0], Scope):
            ref['status'] = 'derived_source_unresolved'
    return ref


def _bindings(scope, node):
    if node is None:
        return []
    if any(isinstance(child, exp.Query) for child in node.walk()):
        # Names inside a nested query have a different scope.
        return [{'status': 'nested_query_unresolved'}]
    values = [_binding(scope, column) for column in node.find_all(exp.Column)]
    return list({json.dumps(value, sort_keys=True): value for value in values}.values())


class GitSqlLineage:
    """Git-backed implementation of the lineage snapshot interface."""

    def __init__(self, repo_path):
        self.repo_path = Path(repo_path).resolve()

    def _git(self, *args):
        # Fixed commands and refs/commit object IDs only. Never fetch, amend,
        # use a shell, or let a partial clone lazily fetch missing objects.
        env = os.environ.copy()
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
                    'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                    'GIT_CONFIG_COUNT', 'GIT_CONFIG_PARAMETERS', 'GIT_NAMESPACE'):
            env.pop(key, None)
        env.update(GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1',
                   GIT_OPTIONAL_LOCKS='0', GIT_ALLOW_PROTOCOL='', GIT_PAGER='cat')
        try:
            return subprocess.run(['git', '--no-pager', '--no-replace-objects', '-C',
                                   str(self.repo_path), *args], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, check=True, timeout=30, env=env).stdout
        except (OSError, subprocess.SubprocessError):
            raise Problem('本地 Git 提交或对象不可读；不会自动获取远端或使用工作树。', 409) from None

    def _files(self, commit):
        raw = self._git('ls-tree', '-r', '-z', '-l', '--full-tree', commit, '--', *DIRECTORIES)
        files = []
        for entry in raw.split(b'\0'):
            if not entry:
                continue
            metadata, path_bytes = entry.split(b'\t', 1)
            mode, kind, oid, size = metadata.split()
            try:
                path = path_bytes.decode('utf-8')
            except UnicodeError:
                raise Problem('生产目录包含无法识别的文件路径；未生成血缘快照。', 422) from None
            parts = path.split('/')
            if (parts[0] not in DIRECTORIES or not path.lower().endswith('.sql') or
                    any(_excluded_name(part.rsplit('.', 1)[0]) for part in parts[1:])):
                continue
            if mode not in {b'100644', b'100755'} or kind != b'blob':
                # Do not follow symlinks or submodules.
                continue
            file_size = int(size)
            files.append((path, oid.decode('ascii'), file_size))
            if len(files) > MAX_FILES or file_size > MAX_FILE_BYTES:
                raise Problem('生产 SQL 文件数量或单文件大小超过血缘扫描上限；未截断。', 413)
        if sum(x[2] for x in files) > MAX_TOTAL_BYTES:
            raise Problem('生产 SQL 总大小超过血缘扫描上限；未截断。', 413)
        return sorted(files)

    def scan(self, target_table: str) -> dict:
        if (not isinstance(target_table, str) or not TABLE_NAME.fullmatch(target_table.lower()) or
                target_table.lower().split('.')[0] not in SCHEMAS or _excluded_name(target_table.split('.')[-1])):
            raise Problem('目标必须是授权生产层的 schema.table，不能是测试表或历史副本。', 422)
        target = target_table.lower()
        commit = self._git('rev-parse', '--verify', REF + '^{commit}').decode('ascii').strip()
        if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', commit):
            raise Problem('本地 Git 引用不是有效提交。', 409)
        observations, diagnostics = [], []
        files = self._files(commit)
        write_locations = []
        coverage = {'files_scanned': len(files), 'bytes_scanned': sum(f[2] for f in files),
                    'statements_parsed': 0, 'parse_failures': 0, 'unresolved_statements': 0}

        def diagnose(code, message, **details):
            if len(diagnostics) >= MAX_DIAGNOSTICS:
                raise Problem('血缘诊断超过扫描上限；未截断。', 413)
            diagnostics.append({'code': code, 'message': message, **details})

        def add(kind, table, base, node, **fields):
            if len(observations) >= MAX_OBSERVATIONS:
                raise Problem('血缘观察超过扫描上限；未截断。', 413)
            value = {'kind': kind, 'table': table, 'parser': 'sqlglot_spark_' + SQLGLOT_VERSION, **base['file'],
                     **_location(node, base['start'], base['end'], base['newlines']),
                     'statement_start_line': bisect.bisect_left(base['newlines'], base['start']) + 1,
                     'statement_end_line': bisect.bisect_left(base['newlines'], base['end'] - 1) + 1, **fields}
            value['id'] = 'obs_' + _sha(_canonical([commit, value]))
            # Multiple visits to precisely the same line and syntax are one observation.
            if value['id'] not in seen:
                observations.append(value)
                seen.add(value['id'])

        seen = set()
        for path, oid, size in files:
            raw = self._git('cat-file', 'blob', oid)
            if len(raw) != size:
                raise Problem('Git 对象大小与固定提交树不符。', 409)
            file_fields = {'path': path, 'sha256': _sha(raw), 'blob_oid': oid}
            try:
                text = raw.decode('utf-8')
                chunks = list(_statement_chunks(text))
            except Exception:
                coverage['parse_failures'] += 1
                diagnose('file_tokenization_failed', '文件不是可解析的 UTF-8 Spark SQL；未推导血缘。', **file_fields,
                         start_line=1, end_line=max(1, raw.count(b'\n') + 1))
                continue
            newlines = [m.start() for m in re.finditer('\n', text)]
            for start, end in chunks:
                base = {'file': file_fields, 'start': start, 'end': end, 'newlines': newlines}
                location = file_fields | _location(None, start, end, newlines)
                try:
                    trees = [tree for tree in parse(text[start:end], read='spark') if tree is not None]
                    if len(trees) != 1:
                        raise ValueError('unexpected statement count')
                    statement = trees[0]
                except Exception:
                    coverage['parse_failures'] += 1
                    diagnose('statement_parse_failed', '语句无法解析；未推导血缘。', **location)
                    continue
                coverage['statements_parsed'] += 1
                if isinstance(statement, exp.Command):
                    coverage['unresolved_statements'] += 1
                    diagnose('unsupported_statement', '解析器将语句作为不透明命令；未推导血缘。', **location)
                    continue
                if not isinstance(statement, (exp.Insert, exp.Create)):
                    if isinstance(statement, (exp.Update, exp.Delete, exp.Merge)):
                        coverage['unresolved_statements'] += 1
                        diagnose('unsupported_write', '此写入类型不在当前 Spark SQL 血缘契约内。', **location)
                    continue
                if isinstance(statement, exp.Create) and str(statement.kind).upper() != 'TABLE':
                    continue
                destination = _identifier(_target(statement))
                if destination is None:
                    if _target(statement) is not None and _excluded_name(_target(statement).name):
                        continue
                    coverage['unresolved_statements'] += 1
                    diagnose('unresolved_write_target', '未能确定写入目标的完整 schema.table；未猜测。', **location)
                    continue
                # Only production-layer statements may be direct producer/consumer jobs.
                if destination.split('.')[0] not in SCHEMAS:
                    continue
                query = statement.expression
                is_create = isinstance(statement, exp.Create)
                if is_create and destination == target:
                    add('declaration', destination, base, None, direction='target',
                        declaration_type='create_table', write_table=destination)
                    if isinstance(statement.this, exp.Schema):
                        for field in statement.this.expressions:
                            if isinstance(field, exp.ColumnDef):
                                add('column_declaration', destination, base, field, direction='target',
                                    write_table=destination, column=field.name, data_type=_expr_text(field.args.get('kind')),
                                    declaration=_expr_text(field))
                    props = statement.args.get('properties')
                    if props:
                        for part in props.find_all(exp.PartitionedByProperty):
                            add('partition_declaration', destination, base, part, direction='target',
                                write_table=destination, declaration=_expr_text(part))
                if is_create and not isinstance(query, exp.Query):
                    continue  # DDL declaration is not a producer statement.
                try:
                    # A leading CTE belongs to the Insert node rather than the query.
                    if isinstance(query, exp.Query) and statement.args.get('with_') is not None:
                        if query.args.get('with_') is not None:
                            raise ValueError('multiple CTE contexts')
                        query = query.copy()
                        query.set('with_', statement.args['with_'].copy())
                    scopes = _reachable_scopes(query) if isinstance(query, exp.Query) else []
                    reads = [(scope, source, _identifier(source)) for scope in scopes
                             for _, (_, source) in scope.selected_sources.items() if isinstance(source, exp.Table)]
                    scope_ok = bool(scopes)
                except Exception:
                    scopes, reads, scope_ok = [], [], False
                if not scope_ok:
                    coverage['unresolved_statements'] += 1
                    diagnose('unresolved_query_scope', '不能建立查询作用域；不推导表或列关系。', **location,
                             write_table=destination)
                sources = {name for _, _, name in reads if name is not None}
                if destination != target and target not in sources:
                    continue
                direction = 'target' if destination == target else 'downstream'
                write_fields = {'write_table': destination, 'direction': direction}
                add('write', destination, base, None, **write_fields,
                    operation='create_table_as_select' if is_create else 'insert_overwrite' if statement.args.get('overwrite') else 'insert_into',
                    partition=_expr_text(_target(statement).args.get('partition')),
                    source_tables=sorted(sources), source_scope_resolved=scope_ok)
                if destination == target:
                    write_locations.append(location)
                for scope, source, name in reads:
                    if name is None:
                        if not any(_excluded_name(part) for part in (source.db, source.name)):
                            diagnose('unresolved_read_table', '读取来源没有明确 schema.table 或使用不受支持的表标识；未猜测。',
                                     **file_fields, **_location(source, start, end, newlines), write_table=destination,
                                     reference=_expr_text(source))
                        else:
                            diagnose('excluded_read_table', '已排除测试表或历史副本读取。', **file_fields,
                                     **_location(source, start, end, newlines), write_table=destination)
                        continue
                    # Explicit read syntax is not a guarantee that branches run or
                    # that a source is deployed or that a conditional branch runs.
                    add('read', name, base, source, **write_fields, alias=source.alias or None,
                        read_table=name, reference_kind='static_qualified_table_reference')
                unresolved_joins = 0
                for scope in scopes:
                    if not isinstance(scope.expression, exp.Select):
                        continue
                    for join in scope.expression.args.get('joins', []):
                        condition = join.args.get('on')
                        using = join.args.get('using') or []
                        right_alias = join.this.alias_or_name
                        right_entry = scope.selected_sources.get(right_alias)
                        bindings = _bindings(scope, condition)
                        right_table = _identifier(right_entry[1]) if right_entry else None
                        direct = bool(right_table and bindings and not using and all(
                            binding['status'] == 'explicit_qualified_reference' for binding in bindings))
                        unresolved_joins += int(not direct)
                        add('join', destination, base, join, **write_fields, join_type=' '.join(
                            part for part in (join.side, join.kind, 'JOIN') if part), right_alias=right_alias or None,
                            right_table=right_table, condition=_expr_text(condition),
                            using=[item.name for item in using], column_references=bindings,
                            resolution='explicit_references_only' if direct else 'unresolved',
                            relationship_cardinality=None)
                if unresolved_joins:
                    diagnose('join_references_unresolved', '部分 JOIN 使用派生来源、无明确限定列或其他未解析引用；不推断关系。',
                             **location, write_table=destination, count=unresolved_joins)
                if not isinstance(query, exp.Select):
                    if scope_ok:
                        diagnose('unresolved_projection_set_operation', '复合查询投影位置未建立列映射；未猜测。',
                                 **location, write_table=destination)
                    continue
                outer = next((scope for scope in scopes if scope.expression is query), None)
                if outer is None:
                    continue
                explicit_columns = []
                if isinstance(statement.this, exp.Schema):
                    definitions = statement.this.expressions
                    explicit_columns = [field.name for field in definitions if isinstance(field, (exp.Identifier, exp.ColumnDef))]
                    if len(explicit_columns) != len(definitions) or len(explicit_columns) != len(query.expressions):
                        explicit_columns = []
                        diagnose('unresolved_insert_columns', '显式目标列与投影数量或结构不一致；未做位置匹配。',
                                 **location, write_table=destination)
                if any(isinstance(expression, exp.Star) or isinstance(expression, exp.Column) and expression.is_star
                       for expression in query.expressions):
                    explicit_columns = []
                    diagnose('wildcard_projection_unresolved', '存在通配符投影；不推定目标列位置或展开源字段。',
                             **location, write_table=destination)
                unresolved_projections = 0
                for index, expression in enumerate(query.expressions):
                    bindings = _bindings(outer, expression)
                    wildcard = isinstance(expression, exp.Star) or isinstance(expression, exp.Column) and expression.is_star
                    target_column = explicit_columns[index] if explicit_columns and not wildcard else None
                    unresolved_projections += int(wildcard or any(b['status'] != 'explicit_qualified_reference' for b in bindings) or not target_column)
                    add('projection', destination, base, expression, **write_fields, ordinal=index + 1,
                        output_name=expression.alias_or_name or None, target_column=target_column,
                        target_column_binding='explicit_position' if target_column else 'unresolved',
                        expression=_expr_text(expression), column_references=bindings,
                        resolution='unresolved' if wildcard or any(b['status'] != 'explicit_qualified_reference' for b in bindings)
                        else 'explicit_references_only' if bindings else 'no_column_reference')
                if unresolved_projections:
                    diagnose('projection_mapping_unresolved', '部分投影未建立显式目标列位置或源字段引用；未按名称猜测映射。',
                             **location, write_table=destination, count=unresolved_projections)
        if not write_locations:
            diagnose('target_write_not_found', '固定提交生产范围内未找到目标表的写入语句；DDL 不等价于生产写入。', table=target)
        if len(write_locations) > 1:
            diagnose('multiple_target_writes', '存在多条目标写入语句；保留全部证据，不选择线上版本。', table=target,
                     locations=write_locations)
        result = {'provider': 'git_sql', 'ref': REF, 'branch': 'origin/master', 'commit': commit, 'target_table': target,
                  'scope': {'directories': list(DIRECTORIES), 'direct_only': True, 'test_excluded': True, 'historical_copy_excluded': True,
                            'working_tree_read': False, 'network_access': False,
                            'limits': {'files': MAX_FILES, 'file_bytes': MAX_FILE_BYTES,
                                       'total_bytes': MAX_TOTAL_BYTES, 'observations': MAX_OBSERVATIONS,
                                       'diagnostics': MAX_DIAGNOSTICS, 'expression_chars': MAX_EXPRESSION_CHARS}},
                  'coverage': coverage, 'observations': observations, 'diagnostics': diagnostics,
                  'evidence_scope': 'committed_sql_static_observations', 'parser': {'name': 'sqlglot', 'version': SQLGLOT_VERSION, 'dialect': 'spark'},
                  'expression_format': 'sqlglot_spark_normalized_not_verbatim',
                  'locator_offsets': 'zero_based_unicode_start_inclusive_end_exclusive',
                  'executed': False, 'approved': False}
        return result | {'snapshot_hash': _sha(_canonical(result))}
