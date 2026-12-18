"""Static proof for a scalar SUM over UNION ALL of per-table distinct counts."""
from __future__ import annotations

from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, build_scope

from .metric_filter_sql import Templates, _parse_source


def _only_args(node, *allowed):
    """Reject clauses outside the supported grammar, including newly added clauses."""
    if any(k not in allowed and v is not None and v != [] for k, v in node.args.items()):
        raise ValueError('unsupported SQL clause')


def _query(scope):
    # SQLGlot strips Subquery wrappers when building scopes, even when a
    # wrapper carries its own LIMIT. Check the AST around each reached scope.
    query = scope.expression
    wrapper = query.parent
    while isinstance(wrapper, exp.Subquery):
        _only_args(wrapper, 'this', 'alias')
        if wrapper.alias_column_names:
            raise ValueError('renamed columns on subquery')
        wrapper = wrapper.parent
    if scope.outer_columns:
        raise ValueError('renamed columns on source')
    return query


def _single_select(scope, *clauses):
    query = _query(scope)
    if not isinstance(query, exp.Select) or len(query.selects) != 1:
        raise ValueError('expected one output with its original name')
    _only_args(query, 'expressions', 'from_', *clauses)
    return query.selects[0]


def _source(scope):
    clause = scope.expression.args.get('from_')
    if clause is None:
        raise ValueError('missing FROM')
    relation = clause.this
    if isinstance(relation, exp.Table):
        _only_args(relation, 'this', 'db', 'catalog', 'alias')
        if not all(isinstance(part, exp.Identifier) and '.' not in part.name for part in relation.parts):
            raise ValueError('expected a named relation')
    elif isinstance(relation, exp.Subquery) and relation.alias:
        _only_args(relation, 'this', 'alias')
    else:
        raise ValueError('unsupported row source')
    if relation.args.get('alias'):
        _only_args(relation.args['alias'], 'this')
    (alias, (_, source)), = scope.selected_sources.items()
    return alias, source


def _column(node, alias):
    if (not isinstance(node, exp.Column) or not isinstance(node.this, exp.Identifier)
            or (node.table and node.table != alias)):
        raise ValueError('column does not resolve to the single source')
    _only_args(node, 'this', 'table')
    return node.name


def _key_columns(key, alias):
    if isinstance(key, exp.Coalesce) and key.expressions:
        _only_args(key, 'this', 'expressions')
        return [_column(col, alias) for col in [key.this, *key.expressions]]
    return [_column(key, alias)]


# Only scalar predicates whose dependencies are explicit in the AST.
_PREDICATE_NODES = (
    exp.And, exp.Or, exp.Not, exp.Paren, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT,
    exp.LTE, exp.Is, exp.In, exp.Between, exp.Column, exp.Identifier, exp.Literal,
    exp.Null, exp.Boolean, exp.CurrentDate, exp.CurrentTimestamp, exp.DateAdd, exp.DateSub,
)


def _filters(where, alias, frozen):
    if where is None:
        return [], []
    predicate = where.this
    fields = []
    for node in predicate.walk(bfs=False):
        if isinstance(node, exp.Column):
            fields.append(_column(node, alias))
        elif isinstance(node, exp.Var) and isinstance(node.parent, (exp.DateAdd, exp.DateSub)) and node.arg_key == 'unit':
            continue
        elif isinstance(node, exp.Anonymous) and node.name.upper() == 'NOW' and not node.expressions:
            continue
        elif not isinstance(node, _PREDICATE_NODES):
            raise ValueError('unsupported predicate')
    # Keep OR groups, NOT IN, date arithmetic and literal spelling from the frozen SQL.
    conjuncts = predicate.flatten(unnest=False) if isinstance(predicate, exp.And) else [predicate]
    texts = [frozen.text(part) for part in conjuncts]
    if not all(texts):
        texts = [frozen.text(predicate)]
    if not all(texts):
        raise ValueError('missing source span for predicate')
    return texts, fields


def _branch(scope, entities, frozen):
    output = _single_select(scope, 'where')
    count = output.unalias()
    if not isinstance(count, exp.Count) or not isinstance(count.this, exp.Distinct):
        raise ValueError('branch must count a distinct key')
    _only_args(count, 'this', 'big_int')
    _only_args(count.this, 'expressions')
    key, = count.this.expressions

    while True:
        alias, source = _source(scope)
        where = scope.expression.args.get('where')
        if isinstance(source, exp.Table):
            break
        if not isinstance(source, Scope) or where is not None:
            raise ValueError('filter or source cannot be mapped to a physical row')
        key_name = _column(key, alias)
        projection = _single_select(source, 'where')
        if projection.output_name != key_name:
            raise ValueError('unresolved distinct key')
        key = projection.unalias()
        scope = source

    if not source.db:
        raise ValueError('physical table is unqualified')
    table = '.'.join(part.name for part in source.parts)
    matches = [e['name'] for e in entities if e['table'] == table]
    if len(matches) != 1:
        raise ValueError('expected one related entity for the qualified table')
    fields = _key_columns(key, alias)
    filters, filter_fields = _filters(where, alias, frozen)
    return {
        'table': table,
        'entity': matches[0],
        'fields': list(dict.fromkeys(fields + filter_fields)),
        'filters': filters,
        'deduplication': f"COUNT(DISTINCT {key.sql(dialect='mysql', comments=False)})",
    }


def _branches(scope, entities, frozen):
    if isinstance(scope.expression, exp.Union):
        union = _query(scope)
        _only_args(union, 'this', 'expression', 'distinct')
        if union.args.get('distinct') is not False:
            raise ValueError('expected a positional UNION ALL')
        left, right = scope.set_operation_scopes
        yield from _branches(left, entities, frozen)
        yield from _branches(right, entities, frozen)
    else:
        yield _branch(scope, entities, frozen)


def analyze_order_union(sql: str, entities: list[dict]) -> dict | None:
    """Return a complete proof for the supported shape, or None. Never execute SQL.

    Each participating SELECT has one output. WHERE is supported at the physical
    table, and pure key projections may rename it before the distinct count.
    The public interface has no output selector for a multi-measure result.
    """
    if (not isinstance(sql, str) or not sql.strip()
            or any(marker in sql.lower() for marker in ('{{', '[[', '/*!', '/*m!', '/*+'))
            or not isinstance(entities, list)
            or not all(isinstance(e, dict) and isinstance(e.get('table'), str)
                       and isinstance(e.get('name'), str) and e['name'].strip() for e in entities)):
        return None
    try:
        frozen = Templates(sql)
        query, = _parse_source(sql, 'mysql')
        if not isinstance(query, exp.Select):
            return None
        ctes = query.args.get('with_')
        if ctes:
            _only_args(ctes, 'expressions')
            names = [cte.alias.casefold() for cte in ctes.expressions]
            if len(names) != len(set(names)):
                return None
            for cte in ctes.expressions:
                _only_args(cte, 'this', 'alias')
        root = build_scope(query)
        output = _single_select(root, 'with_')
        total = output.unalias()
        if not output.alias or not isinstance(total, exp.Sum):
            return None
        _only_args(total, 'this')
        alias, union = _source(root)
        summed_column = _column(total.this, alias)
        if not isinstance(union, Scope) or not isinstance(union.expression, exp.Union):
            return None
        branches = list(_branches(union, entities, frozen))
        if union.expression.selects[0].output_name != summed_column:
            return None
        if len({branch['table'] for branch in branches}) != len(branches):
            return None
        formula = total.sql(dialect='mysql', comments=False)
        return {
            'measure': output.alias,
            'formula': formula,
            'combination': f'各分支分别去重计数，经 UNION ALL 合并后用 {formula} 求和。',
            'branches': branches,
        }
    except (SqlglotError, ValueError, RecursionError):
        return None
