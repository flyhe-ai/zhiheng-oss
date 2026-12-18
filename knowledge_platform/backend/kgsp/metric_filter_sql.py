"""Read-only SQL filter and selected-projection lineage over frozen SQLGlot scopes."""
import re
from bisect import bisect_right
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from sqlglot import Dialect, exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope


_TEMPLATE_TOKENS = re.compile(
    r"""--[^\n]*|/\*[\s\S]*?\*/|'(?:''|\\.|[^'\\])*'|"(?:""|\\.|[^"\\])*"|`(?:``|[^`])*`"""
    r"""|\[\[[\s\S]*?\]\]|\{\{[^{}]+\}\}|\[\[|\]\]|\{\{|\}\}"""
)


class Templates:
    def __init__(self, sql):
        self.original = sql
        self.spans = []
        self.starts = []
        prefix = '__kgsp_filter_'
        while prefix in sql.casefold():
            prefix += 'x'
        self.prefix = prefix
        delta = 0

        def mask(match):
            nonlocal delta
            raw = match[0]
            if raw in {'[[', ']]', '{{', '}}'}:
                raise ValueError('unbalanced template')
            if not raw.startswith(('[[', '{{')):
                return raw
            optional = raw.startswith('[[')
            inner = raw[2:-2].strip()
            if not inner or (optional and '[[' in inner):
                raise ValueError('unsupported template')
            token = prefix + str(len(self.spans)) + '__'
            leading = re.match(r'(AND|OR|WHERE|HAVING|QUALIFY)\b', inner, re.I) if optional else None
            keyword = leading[0].upper() if leading else ''
            replacement = f' {keyword} {token} ' if keyword else token
            start = match.start() + delta
            self.starts.append(start)
            self.spans.append((start + len(replacement) - 1, match.start(), match.end() - 1))
            delta += len(replacement) - len(raw)
            return replacement

        self.sql = _TEMPLATE_TOKENS.sub(mask, sql)

    def offset(self, pos, *, end=False):
        index = bisect_right(self.starts, pos) - 1
        if index < 0:
            return pos
        masked_end, raw_start, raw_end = self.spans[index]
        if pos <= masked_end:
            return raw_end if end else raw_start
        return raw_end + pos - masked_end

    def text(self, node):
        span = node.meta.get('frozen_span')
        if span is None:
            return ''
        start, end = span
        return self.original[self.offset(start):self.offset(end, end=True) + 1].strip()


class SourceSpans:
    """Record original token boundaries before dialect parsers normalize functions or NULL tests."""
    def _span(self, start, expr):
        if expr is not None and start is not None and self._prev.end >= start:
            expr.meta['frozen_span'] = (start, self._prev.end)
        return expr

    def _parse_disjunction(self):
        start = self._curr.start
        return self._span(start, super()._parse_disjunction())

    def _parse_equality(self, *args, **kwargs):
        start = self._curr.start
        return self._span(start, super()._parse_equality(*args, **kwargs))

    def _parse_function(self, *args, **kwargs):
        start = self._curr.start
        return self._span(start, super()._parse_function(*args, **kwargs))

    def _parse_case(self):
        start = self._prev.start  # CASE was consumed by the dialect's primary-expression parser.
        return self._span(start, super()._parse_case())


@lru_cache(maxsize=3)
def _parser_type(dialect_name):
    dialect = Dialect.get_or_raise(dialect_name)
    return type('FrozenSourceParser', (SourceSpans, dialect.parser_class), {})


def _parse_source(sql, dialect_name):
    dialect = Dialect.get_or_raise(dialect_name)
    return _parser_type(dialect_name)(dialect=dialect).parse(dialect.tokenize(sql), sql)


def _body(node):
    return node.this if isinstance(node, exp.Alias) else node


def _local(node):
    return node.walk(prune=lambda e: isinstance(e, exp.Query))


def _dialects(sql):
    if re.search(r'UTC_TIMESTAMP|INTERVAL\s+\d+\s+HOUR|FIND_IN_SET', sql, re.I):
        return ('mysql', 'spark', 'trino')
    return ('spark', 'mysql', 'trino') if '`' in sql else ('trino', 'mysql', 'spark')


def _is_zero(value):
    if isinstance(value, exp.Literal) and not value.is_string:
        try:
            return Decimal(value.this) == 0
        except InvalidOperation:
            return False
    return False


def _gates_aggregate(node):
    operand = node
    while isinstance(operand.parent, (exp.Paren, exp.Distinct)):
        operand = operand.parent
    agg = operand.parent
    if not isinstance(agg, (exp.Sum, exp.Count)) or agg.this is not operand:
        return False
    if isinstance(node, exp.Case):
        default = node.args.get('default')
        values = [branch.args.get('true') for branch in node.args['ifs']]
    else:
        default = node.args.get('false')
        values = [node.args.get('true')]
    def neutral(value):
        return value is None or isinstance(value, exp.Null) or (isinstance(agg, exp.Sum) and _is_zero(value))
    return neutral(default) and any(not neutral(value) for value in values)


def _metric_conditions(expression, scope, render, report):
    for node in _local(expression):
        if isinstance(node, exp.If) and isinstance(node.parent, exp.Case):
            continue
        if isinstance(node, (exp.Case, exp.If, exp.CountIf, exp.Filter)):
            # Some dialects rewrite FILTER into a CASE during generation. Keep the original clause kind.
            if isinstance(node, exp.Filter) and isinstance(node.expression, exp.Where):
                text = render(node)
                if not text:
                    text = render(node.expression.this)
            else:
                text = render(node)
            if text:
                if isinstance(node, (exp.Case, exp.If)) and not _gates_aggregate(node):
                    report.add('definition', scope + ' · 计算分支', text)
                else:
                    report.add('metric', scope, text)


def formula_conditions(measure, report):
    if isinstance(measure, str) and measure.strip():
        for dialect in _dialects(measure):
            try:
                templates = Templates(measure)
                body, = _parse_source(templates.sql, dialect)
                _metric_conditions(body, '冻结度量表达式', templates.text, report)
                return
            except (SqlglotError, ValueError, RecursionError):
                continue


class QueryFilters:
    def __init__(self, root, templates, dialect, report):
        self.root = root
        self.templates = templates
        self.dialect = dialect
        self.report = report
        self.scopes = {id(s.expression): s for s in root.traverse()}
        self.seen_rows = set()
        self.seen_projections = set()

    def render(self, node):
        text = self.templates.text(node)
        if not text:
            self.report.gap('有表达式无法定位到冻结 SQL 原文。')
        return text

    def label(self, scope):
        parent = scope.expression.parent
        name = parent.alias if isinstance(parent, (exp.CTE, exp.Subquery)) and parent.alias else (
            '结果集' if scope is self.root else '子查询')
        sources = []
        for alias, (node, _) in scope.selected_sources.items():
            sources.append(node.sql(dialect=self.dialect, comments=False) if isinstance(node, exp.Table) else alias)
        return name + ('（' + '、'.join(sources) + '）' if sources else '')

    def parameters(self, text, label):
        for match in _TEMPLATE_TOKENS.finditer(text):
            raw = match[0]
            if raw.startswith(('--', '/*')):
                continue
            if '{{' in raw or raw.startswith('[['):
                self.report.add('parameter', label, raw, raw.startswith('[['))
                self.report.gap('模板参数的运行时取值未冻结。')

    def independent_optional(self, fragment):
        match = re.fullmatch(r'\[\[\s*AND\b(.*)\]\]', fragment, re.I | re.S)
        if not match:
            return False
        # An unparenthesized OR in the optional body can change the surrounding WHERE.
        # Parentheses, BETWEEN and quoted strings are interpreted by the same SQL parser.
        try:
            body = parse_one(Templates(match[1].strip()).sql, read=self.dialect)
            return not isinstance(body, exp.Or)
        except (SqlglotError, ValueError, RecursionError):
            return False

    def predicate(self, kind, node, label):
        text = self.render(node)
        if not text:
            return
        optional = [m[0] for m in _TEMPLATE_TOKENS.finditer(text) if m[0].startswith('[[')]
        parts = [text]
        if kind != 'join' and isinstance(node, exp.And):
            conjuncts = [self.templates.text(part) for part in node.flatten(unnest=False)]
            if all(conjuncts) and all(tag in conjuncts and self.independent_optional(tag) for tag in optional):
                parts = conjuncts
        for part in parts:
            if part in optional:
                self.parameters(part, label + ' · ' + kind.upper())
                continue
            self.report.add(kind, label, part)
            if any(tag in part for tag in optional):
                self.report.gap('可选片段影响布尔组合；保留完整原文，仅 [[…]] 内的片段可省略。')
            else:
                self.parameters(part, label + ' · ' + kind.upper())
        self.subqueries(node)

    def subqueries(self, expression):
        for node in _local(expression):
            nested = self.scopes.get(id(node))
            if nested:
                self.rows(nested)

    def rows(self, scope):
        if scope in self.seen_rows:
            return
        self.seen_rows.add(scope)
        query = scope.expression
        if isinstance(query, exp.SetOperation):
            for branch in scope.set_operation_scopes:
                self.rows(branch)
            return
        if not isinstance(query, exp.Select):
            self.report.gap('部分行来源无法静态解析。')
            return
        label = self.label(scope)
        for kind in ('where', 'having', 'qualify'):
            clause = query.args.get(kind)
            if clause is not None:
                self.predicate(kind, clause.this, label)
        for join in query.args.get('joins') or []:
            relation = ' '.join(filter(None, [join.side, join.kind, 'JOIN', join.this.alias_or_name]))
            constraint = join.args.get('on')
            if constraint is not None:
                self.predicate('join', constraint, label + ' · ' + relation)
            elif join.args.get('using'):
                names = [c.name for c in join.args['using']]
                self.report.add('join', label + ' · ' + relation, 'USING (' + ', '.join(names) + ')')
            elif join.args.get('method') == 'NATURAL':
                self.report.gap('NATURAL JOIN 的共同字段未冻结。')
        for _, src in scope.selected_sources.values():
            if isinstance(src, Scope):
                self.rows(src)
        if any(query.args.get(k) for k in ('connect', 'match', 'prewhere', 'laterals')):
            self.report.gap('存在尚未展开的行来源或条件。')

    def projection(self, scope, index, metric=False):
        key = (scope, index, metric)
        if key in self.seen_projections:
            return
        self.seen_projections.add(key)
        if scope.set_operation_scopes:
            for branch in scope.set_operation_scopes:
                self.projection(branch, index, metric)
            return
        outputs = scope.expression.selects
        if index >= len(outputs):
            self.report.gap('集合分支的输出位置未能对齐。')
            return
        output = outputs[index]
        body = _body(output)
        label = self.label(scope)
        if metric:
            _metric_conditions(body, label, self.render, self.report)
        self.parameters(self.templates.text(body), label + ' · 度量')
        if scope is not self.root and not (isinstance(body, exp.Column) and body.name == output.alias_or_name):
            text = self.render(body)
            if text:
                self.report.add('definition', label, f'{output.alias_or_name} = {text}' if output.alias_or_name else text)
        self.subqueries(body)
        for column in (n for n in _local(body) if isinstance(n, exp.Column)):
            self.follow(scope, column, metric and isinstance(body, exp.Column))

    def follow(self, scope, column, metric):
        sources = [(name, src) for name, (_, src) in scope.selected_sources.items()
                   if not column.table or name.casefold() == column.table.casefold()]
        candidates = []
        opaque = 0
        for _, src in sources:
            if not isinstance(src, Scope):
                opaque += 1
                continue
            for index, projection in enumerate(src.expression.selects):
                if projection.is_star:
                    self.report.gap('通配投影的字段定义未完全冻结。')
                elif projection.alias_or_name.casefold() == column.name.casefold():
                    candidates.append((src, index))
        if len(candidates) == 1 and not opaque:
            self.projection(*candidates[0], metric=metric)
        elif candidates or (sources and not opaque):
            self.report.gap('部分派生字段缺少唯一的输出映射。')

    def selected(self, measure, name, index):
        outputs = self.root.expression.selects
        if index is not None and 0 <= index < len(outputs):
            return index
        for hint in (name, measure):
            if isinstance(hint, str) and hint:
                matches = [i for i, p in enumerate(outputs) if p.alias_or_name.casefold() == hint.casefold()]
                if len(matches) == 1:
                    return matches[0]
        if isinstance(measure, str) and measure.strip():
            try:
                target = parse_one(measure, read=self.dialect)
                matches = [i for i, p in enumerate(outputs) if _body(p) == target]
                if len(matches) == 1:
                    return matches[0]
            except (SqlglotError, ValueError):
                pass
        return None


def sql_filters(sql, measure, name, report, statement_index=None, projection_index=None):
    templates = Templates(sql)
    root = None
    for dialect in _dialects(templates.sql):
        try:
            statements = _parse_source(templates.sql, dialect)
            if statement_index is None and len(statements) != 1:
                report.gap('冻结 SQL 含多条语句，缺少指定语句位置。')
                return
            pos = 0 if statement_index is None else statement_index
            if not 0 <= pos < len(statements):
                break
            tree = statements[pos]
            if isinstance(tree, exp.Insert):
                tree = tree.expression
            if not isinstance(tree, exp.Query):
                continue
            root = build_scope(tree)
            if root is not None:
                break
        except (SqlglotError, ValueError, RecursionError):
            continue
    if root is None:
        report.gap('冻结 SQL 未能解析为受支持的查询。')
        formula_conditions(measure, report)
        return
    analyzer = QueryFilters(root, templates, dialect, report)
    analyzer.rows(root)
    index = analyzer.selected(measure, name, projection_index)
    if index is None:
        report.gap('未能唯一绑定当前度量的输出投影。')
        formula_conditions(measure, report)
    else:
        analyzer.projection(root, index, metric=True)
