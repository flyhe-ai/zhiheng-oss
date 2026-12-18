"""Read-only comparison of target projections and JOIN keys in a fixed SQL snapshot."""
from collections import defaultdict

from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import Scope

from .git_sql_lineage import (_expr_text, _identifier, _location, _reachable_scopes,
                              _sha, _statement_chunks, _target)
from .kb.service import Problem


def _reduces_rows(query):
    return bool(query.args.get('group') or query.args.get('distinct') or query.args.get('limit')
                or isinstance(query, exp.SetOperation))


def _trace(scope, node, line, depth=0):
    """Follow only a simple column passed through explicit SELECT lists."""
    if isinstance(node, exp.Alias):
        node = node.this
    if depth > 48 or not isinstance(node, exp.Column) or node.is_star or node.db or node.catalog:
        return None, []
    sources = scope.selected_sources
    if node.table:
        choices = [item for alias, item in sources.items() if alias.lower() == node.table.lower()]
    else:
        choices = list(sources.values())
    step = {'name': node.sql(dialect='spark', comments=False), 'line': line(node)}
    if len(choices) != 1:
        return None, [step]
    reference, child = choices[0]
    if reference.alias_column_names:
        return None, [step]
    if isinstance(child, exp.Table):
        table = _identifier(child)
        return ({'table': table, 'column': node.name.lower()} if table else None), [step]
    if not isinstance(child, Scope) or not isinstance(child.expression, exp.Select) or child.outer_columns:
        return None, [step]
    step['reduced_rows'] = _reduces_rows(child.expression)
    outputs = child.expression.expressions
    if any(col.is_star for col in outputs):
        return None, [step]
    matching = [col for col in outputs if col.alias_or_name.lower() == node.name.lower()]
    if len(matching) != 1:
        return None, [step]
    origin, nested = _trace(child, matching[0], line, depth + 1)
    return origin, [step, *nested]


def _right_shape(scope, alias):
    entry = scope.selected_sources.get(alias)
    if not entry or not isinstance(entry[1], Scope):
        return 'rows'
    query = entry[1].expression
    if isinstance(query, exp.SetOperation):
        return 'set_operation'
    if query.args.get('group') or query.args.get('distinct'):
        return 'grouped'
    if any(isinstance(n, exp.Window) for col in query.selects for n in col.walk()):
        return 'window'
    return 'derived'


def _right_context(scope, alias):
    entry = scope.selected_sources.get(alias)
    if not entry:
        return [], []
    pending = [entry[1]]
    seen, tables, ops = set(), set(), set()
    while pending:
        source = pending.pop()
        if isinstance(source, exp.Table):
            name = _identifier(source)
            if name:
                tables.add(name)
        elif isinstance(source, Scope) and id(source) not in seen:
            seen.add(id(source))
            query = source.expression
            for key, label in [('group', 'group_by'), ('limit', 'limit'), ('distinct', 'distinct')]:
                if query.args.get(key):
                    ops.add(label)
            if isinstance(query, exp.SetOperation):
                ops.add('set_operation')
            for col in query.selects:
                if col.find(exp.Window):
                    ops.add('window')
                if col.find(exp.AggFunc):
                    ops.add('aggregate')
            pending.extend(s for _, s in source.selected_sources.values())
            pending.extend(source.set_operation_scopes)
    return sorted(tables), sorted(ops)


def _conjuncts(node):
    if isinstance(node, exp.Paren):
        yield from _conjuncts(node.this)
    elif isinstance(node, exp.And):
        yield from _conjuncts(node.this)
        yield from _conjuncts(node.expression)
    else:
        yield node


def _join_row(scope, join, observation, focus, location):
    condition = join.args.get('on')
    pairs = []
    residual = False
    right_alias = join.this.alias_or_name
    reduced_right_key = False
    for term in _conjuncts(condition):
        if not isinstance(term, exp.EQ) or not all(isinstance(n, exp.Column) for n in (term.this, term.expression)):
            residual = True
            continue
        columns = [term.this, term.expression]
        aliases = [n.table.lower() for n in columns]
        if not all(aliases) or len(set(aliases)) != 2 or right_alias.lower() not in aliases:
            residual = True
            continue
        sides = []
        for col in columns:
            origin, steps = _trace(scope, col, lambda n: location(n)['start_line'])
            if col.table.lower() == right_alias.lower() and any(step.get('reduced_rows') for step in steps):
                reduced_right_key = True
            sides.append({'name': _expr_text(col), 'origin': origin})
        pairs.append({'left': sides[0], 'right': sides[1], 'line': location(term)['start_line'],
                      'focus': bool(focus and any(side['origin'] == focus for side in sides))})
    focused = [pair for pair in pairs if pair['focus']]
    unknown = any(not p[s]['origin'] for p in pairs for s in ('left','right'))
    shape = _right_shape(scope, right_alias)
    match = 'source_key' if focused else 'unresolved' if not focus or residual or unknown or not pairs else 'other'
    tables, operations = _right_context(scope, right_alias)
    if focused:
        if join.kind in {'ANTI', 'SEMI'}:
            assessment = 'existence_filter'
        elif shape == 'grouped' or reduced_right_key:
            assessment = 'grouped_return'
        elif any(p['left']['origin'] == p['right']['origin'] for p in focused):
            assessment = 'same_source'
        elif any(not p[s]['origin'] for p in focused for s in ('left','right')):
            assessment = 'unresolved_endpoint'
        else:
            assessment = 'distinct_endpoints'
    else:
        assessment = 'not_established'
    span = location(condition) if condition is not None else location(join)
    return {'id': observation['id'], 'path': observation['path'], 'line': span['start_line'],
            'end_line': span['end_line'], 'join_type': observation['join_type'], 'right_alias': right_alias,
            'condition': observation.get('condition'), 'match': match, 'pairs': pairs,
            'has_residual': residual, 'right_shape': shape, 'assessment': assessment,
            'right_sources': tables, 'right_operations': operations}


def _ddl_position(ddl, insert, field):
    """Use the repository's declared layout only when every output corroborates its ordinal."""
    if not (isinstance(ddl, exp.Create) and isinstance(ddl.this, exp.Schema)
            and isinstance(insert, exp.Insert) and isinstance(insert.this, exp.Table)
            and not insert.args.get('by_name') and isinstance(insert.expression, exp.Select)):
        return None
    if _identifier(_target(ddl)) != _identifier(_target(insert)):
        return None
    columns = ddl.this.expressions
    if not columns or not all(isinstance(col, exp.ColumnDef) for col in columns):
        return None
    names = [col.name.lower() for col in columns]
    outputs = insert.expression.expressions
    if (len(names) != len(set(names)) or field not in names or any(col.is_star for col in outputs)
            or names != [col.output_name.lower() for col in outputs]):
        return None
    parts = list(ddl.find_all(exp.PartitionedByProperty))
    static = insert.this.args.get('partition')
    if parts or static:
        if (len(parts) != 1 or not isinstance(parts[0].this, exp.Schema) or not static
                or not all(isinstance(col, exp.ColumnDef) for col in parts[0].this.expressions)
                or not all(isinstance(term, exp.EQ) and isinstance(term.this, exp.Column)
                           and not term.this.table and isinstance(term.expression, exp.Literal)
                           for term in static.expressions)):
            return None
        partition_names = [col.name.lower() for col in parts[0].this.expressions]
        if (not partition_names or set(partition_names) & set(names)
                or len(set(partition_names)) != len(partition_names)
                or partition_names != [term.this.name.lower() for term in static.expressions]):
            return None
    return names.index(field) + 1


def inspect_joins(reader, snapshot, field):
    table = snapshot['target_table']
    observations = [o for o in snapshot['observations'] if o['direction'] == 'target' and o['table'] == table]
    if not any(o.get('column') == field or o.get('target_column') == field for o in observations):
        raise Problem('所选字段未出现在本次目标表快照中。', 422)
    declarations = [o for o in observations if o['kind'] == 'declaration']
    ddl_path = declarations[0]['path'] if len(declarations) == 1 else None
    files = defaultdict(list)
    for o in observations:
        if o['kind'] == 'join' or (o['kind'] == 'projection' and (o.get('target_column') == field or
                (o.get('target_column') is None and o['path'] == ddl_path and o.get('output_name', '') == field))):
            files[(o['path'], o['blob_oid'], o['sha256'])].append(o)
    projections, joins = [], []
    for (path, oid, sha), items in files.items():
        raw = reader._git('cat-file', 'blob', oid)
        if _sha(raw) != sha:
            raise Problem('SQL 文件摘要已变化。', 409)
        text = raw.decode('utf-8')
        newlines = [i for i, c in enumerate(text) if c == '\n']
        join_obs = {(o['start_char'], o['end_char']): o for o in items if o['kind'] == 'join'}
        chunks = list(_statement_chunks(text))
        ddl = None
        for start, end in chunks:
            current = [o for o in items if start <= o['start_char'] < end]
            if not current:
                if path == ddl_path and len(chunks) == 2 and start == chunks[0][0]:
                    ddl = parse_one(text[start:end], read='spark')
                continue
            statement = parse_one(text[start:end], read='spark')
            if _identifier(_target(statement)) != table:
                continue
            query = statement.expression
            if statement.args.get('with_') and isinstance(query, exp.Query):
                query = query.copy()
                query.set('with_', statement.args['with_'].copy())
            scopes = _reachable_scopes(query) if isinstance(query, exp.Query) else []
            outer = next((s for s in scopes if s.expression is query), None)
            def location(node):
                return _location(node, start, end, newlines)
            focus = None
            projected = [o for o in current if o['kind'] == 'projection']
            if len(projected) == 1 and outer and isinstance(query, exp.Select):
                o = projected[0]
                binding = 'explicit_position' if o.get('target_column') == field else 'same_file_ddl_position'
                if binding == 'same_file_ddl_position' and _ddl_position(ddl, statement, field) != o['ordinal']:
                    o = None
            else:
                o = None
            if o is not None:
                expression = query.expressions[o['ordinal'] - 1]
                focus, steps = _trace(outer, expression, lambda n: location(n)['start_line'])
                projections.append({'path': path, 'line': o['start_line'], 'expression': o['expression'],
                                    'origin': focus, 'steps': steps, 'binding': binding})
            for scope in scopes:
                for join in scope.expression.args.get('joins', []):
                    pos = location(join)
                    o = join_obs.get((pos['start_char'], pos['end_char']))
                    if o:
                        row = _join_row(scope, join, o, focus, location)
                        row['scope_level'] = 'target_projection' if scope is outer else 'nested'
                        joins.append(row)
    if {j['id'] for j in joins} != {o['id'] for o in observations if o['kind'] == 'join'}:
        raise Problem('JOIN 定位未能与固定快照逐项对齐，请核对来源。', 409)
    return {'field': field, 'table': table, 'commit': snapshot['commit'], 'projections': projections,
            'joins': sorted(joins, key=lambda j: (j['path'], j['line'], j['id']))}
