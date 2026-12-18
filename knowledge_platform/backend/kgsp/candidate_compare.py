"""Read-only comparison of an imported GMV SQL attribute with the local trial definition."""
from sqlglot import exp, parse
from sqlglot.errors import ParseError


def _conjuncts(node):
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _has_type_filter(where):
    if where is None:
        return False
    for node in _conjuncts(where.this):
        if not isinstance(node, exp.NEQ):
            continue
        sides = (node.left, node.right)
        if any(isinstance(side, exp.Column) and side.name.lower() == 'order_create_type' for side in sides) \
                and any(isinstance(side, exp.Literal) and side.this == '10' for side in sides):
            return True
    return False


def compare_gmv(candidate, baseline):
    sql = candidate['payload'].get('sql', '')
    expression = None
    try:
        statements = [part for part in parse(sql, read='spark') if part is not None]
        if len(statements) == 1:
            expression = statements[0]
    except (ParseError, ValueError):
        pass
    simple = isinstance(expression, exp.Select) and len(list(expression.find_all(exp.Table))) == 1 \
        and not list(expression.find_all(exp.Join)) and not list(expression.find_all(exp.Subquery)) \
        and expression.args.get('with_') is None
    table = next(expression.find_all(exp.Table), None) if simple else None
    table_name = '.'.join(part for part in [table.db, table.name] if part) if table else None
    sums = list(expression.find_all(exp.Sum)) if simple else []
    measure = sums[0].this.name if len(sums) == 1 and isinstance(sums[0].this, exp.Column) else None
    has_filter = _has_type_filter(expression.args.get('where')) if simple else None
    # Compare the whole projected aggregate, so SUM(x)*2 or SUM(DISTINCT x)
    # cannot be accepted just because a matching column appears inside it.
    projections = [item.this if isinstance(item, exp.Alias) else item
                   for item in expression.expressions] if simple else []
    aggregates = [item for item in projections if item.find(exp.AggFunc) is not None]
    formula = aggregates[0].copy() if len(aggregates) == 1 else None
    if formula is not None:
        for column in formula.find_all(exp.Column):
            column.set('table', None)
    formula_sql = formula.sql(dialect='spark') if formula is not None else None

    def check(key, label, expected, actual, known=True):
        return {'key': key, 'label': label, 'baseline': expected,
                'candidate': actual if known else '无法从候选 SQL 确认',
                'status': 'unknown' if not known else 'match' if expected.lower() == actual.lower() else 'conflict'}

    checks = [
        check('table', '来源表', baseline['table'], table_name, table_name is not None),
        check('measure', '聚合字段', baseline['measure'], measure, measure is not None),
        check('formula', '聚合公式', f"SUM({baseline['measure']})", formula_sql, formula_sql is not None),
        check('filter', '订单类型过滤', 'order_create_type <> 10',
              'order_create_type <> 10' if has_filter else '未包含该过滤条件', has_filter is not None),
        check('event_time', '业务时间', baseline['event_time'], None, False),
        check('grain', '统计粒度', '商品行金额汇总', None, False),
    ]
    # A direct SUM over a cast may change precision or rounding. Preserve the
    # expression for review without claiming either equivalence or conflict.
    if isinstance(formula, exp.Sum) and isinstance(formula.this, exp.Cast) and isinstance(formula.this.this, exp.Column) and formula.this.this.name.lower() == baseline['measure'].lower():
        formula_check = next(item for item in checks if item['key'] == 'formula')
        formula_check['status'] = 'unknown'
        formula_check['candidate'] = formula_sql + '（类型转换的精度影响待核实）'
    return {'metric_id': baseline['id'], 'metric_label': baseline['label'],
            'baseline': {'content_hash': baseline['content_hash'], 'evidence': baseline['evidence'],
                         'published': baseline['published'], 'business_status': baseline['business_status']},
            'candidate': {'id': candidate['id'], 'content_hash': candidate['content_hash'],
                          'sql': sql, 'evidence': candidate['evidence'], 'state': candidate['state'],
                          'published': False},
            'checks': checks, 'requires_review': True, 'executable': False,
            'scope': '静态结构比对；导入来源未认证，未执行 SQL，未进行金额对账或业务批准'}
