"""Conservative, non-executing extraction of metric facts from source evidence."""
from __future__ import annotations

import re

from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from .metric_filter_mbql import MbqlFilters
from .metric_filter_sql import formula_conditions, sql_filters
from .source_connectors import normalize_dataset_query


def _fact(key, label, value, status='unknown', basis='Metabase SQL 静态解析'):
    return {'key': key, 'label': label, 'value': value, 'status': status, 'basis': basis}


class FilterAnalysis:
    def __init__(self):
        self.rules = []
        self.notes = []
        self.seen = set()

    def add(self, kind, scope, expression, optional=False):
        key = (kind, scope, expression, optional)
        if key not in self.seen:
            self.seen.add(key)
            rule = {'kind': kind, 'scope': scope, 'expression': expression}
            if optional:
                rule['optional'] = True
            self.rules.append(rule)

    def gap(self, note):
        if note not in self.notes:
            self.notes.append(note)

    def result(self):
        if self.notes:
            return {'status': 'partial' if self.rules else 'unknown', 'rules': self.rules, 'notes': self.notes}
        return {'status': 'found' if self.rules else 'none', 'rules': self.rules}


def extract_filter_analysis(*, measure=None, name=None, dataset_query=None, source_sql=None, filters=None,
                            fields=(), statement_index=None, projection_index=None):
    """Project evidence from the supplied revision only; never resolve a live source or a parameter."""
    report = FilterAnalysis()
    mbql = MbqlFilters(report, fields or [])
    try:
        for rule in filters or []:
            condition = rule.get('condition') if isinstance(rule, dict) else rule
            if isinstance(condition, str) and condition.strip():
                if '{{' in condition or '[[' in condition:
                    report.add('parameter', '指标定义中的过滤条件', condition, '[[' in condition)
                    report.gap('参数的运行时取值未冻结。')
                else:
                    report.add('where', '指标定义中的过滤条件', condition)
            else:
                report.gap('定义中有未能解析的过滤条件。')
        query = normalize_dataset_query(dataset_query) if isinstance(dataset_query, dict) else {}
        if query.get('type') == 'native' and isinstance(query.get('native'), dict):
            source_sql = query['native'].get('query')
        if isinstance(source_sql, str) and source_sql.strip():
            sql_filters(source_sql, measure, name, report, statement_index, projection_index)
        elif query.get('type') == 'query' or query.get('lib/type') == 'mbql/query':
            mbql.stages(query, measure, name)
        else:
            if isinstance(measure, list):
                mbql.metric(measure, '冻结度量表达式')
            else:
                formula_conditions(measure, report)
            report.gap('缺少可核对的完整冻结查询，来源过滤范围未确定。')
    except (SqlglotError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        report.gap('部分查询结构未能静态解析。')
    return report.result()


def _sql_expression(value):
    if not isinstance(value, str) or not value.strip():
        return None
    for dialect in ('spark', 'mysql', 'trino'):
        try:
            return parse_one(value, read=dialect)
        except (SqlglotError, ValueError):
            continue
    return None



def _where_clauses(sql):
    """Return WHERE payloads from original SQL without dialect reformatting."""
    if not isinstance(sql, str):
        return []
    clauses = []
    depth = 0
    quote = None
    i = 0
    where_tokens = []
    while i < len(sql):
        char = sql[i]
        if quote:
            if char == quote:
                if i + 1 < len(sql) and sql[i + 1] == quote:
                    i += 2; continue
                quote = None
            elif char == "\\" and i + 1 < len(sql):
                i += 2; continue
            i += 1; continue
        if char in "'\"`":
            quote = char; i += 1; continue
        if char == '(':
            depth += 1; i += 1; continue
        if char == ')':
            depth = max(0, depth - 1); i += 1; continue
        match = re.match(r'[A-Za-z_]+', sql[i:])
        if match:
            word = match.group(0)
            if word.casefold() == 'where':
                where_tokens.append((i + len(word), depth))
            i += len(word); continue
        i += 1

    boundaries = {'group', 'order', 'having', 'qualify', 'limit', 'union', 'window', 'cluster', 'distribute', 'sort'}
    for start, base_depth in where_tokens:
        i = start
        depth = base_depth
        quote = None
        end = len(sql)
        while i < len(sql):
            char = sql[i]
            if quote:
                if char == quote:
                    if i + 1 < len(sql) and sql[i + 1] == quote:
                        i += 2; continue
                    quote = None
                elif char == "\\" and i + 1 < len(sql):
                    i += 2; continue
                i += 1; continue
            if char in "'\"`":
                quote = char; i += 1; continue
            if char == '(':
                depth += 1; i += 1; continue
            if char == ')':
                if depth == base_depth:
                    end = i; break
                depth -= 1; i += 1; continue
            match = re.match(r'[A-Za-z_]+', sql[i:])
            if match:
                word = match.group(0).casefold()
                if depth == base_depth and word in boundaries:
                    end = i; break
                i += len(match.group(0)); continue
            if char == ';' and depth == base_depth:
                end = i; break
            i += 1
        value = sql[start:end].strip().rstrip(';').strip()
        if value:
            clauses.append(value)
    return clauses


def extract_metric_evidence(dataset_query, lineage, measure_expression):
    """Extract visible facts; unknown business semantics remain explicitly unresolved."""
    query = normalize_dataset_query(dataset_query or {})
    raw_sql = query.get('native', {}).get('query', '') if query.get('type') == 'native' else ''
    templated = bool(re.search(r'\{\{|\[\[', raw_sql))
    parse_sql = re.sub(r'\{\{[^{}]+\}\}', "'__METABASE_PARAMETER__'", raw_sql).replace('[[', '').replace(']]', '')
    tree = _sql_expression(parse_sql)
    basis = 'Metabase SQL 静态解析' if tree is not None else 'Metabase 查询结构；业务含义待核实'

    tables = lineage.get('tables') or []
    table_status = 'found' if tables else 'unknown'
    facts = [_fact('source_tables', '来源表', '、'.join(tables) if tables else '当前证据未能定位物理表', table_status, basis)]

    measure_ast = _sql_expression(measure_expression)
    aggregate = next((node for node in measure_ast.walk() if isinstance(node, exp.AggFunc)), None) if measure_ast else None
    measure_cols = list(aggregate.find_all(exp.Column)) if aggregate else []
    if aggregate and measure_cols:
        fields = '、'.join(dict.fromkeys('.'.join(part for part in (col.table, col.name) if part) for col in measure_cols))
        facts.append(_fact('measure_field', '计算字段', fields, 'found', basis))
        facts.append(_fact('aggregation', '聚合方式', aggregate.key.upper(), 'found', basis))
    elif measure_expression:
        facts.append(_fact('measure_field', '计算字段', str(measure_expression), 'unknown', basis))
        facts.append(_fact('aggregation', '聚合方式', '当前证据未能解析聚合方式', 'unknown', basis))
    else:
        facts.extend([_fact('measure_field', '计算字段', '当前证据未能定位', 'unknown', basis),
                      _fact('aggregation', '聚合方式', '当前证据未能定位', 'unknown', basis)])

    clauses = _where_clauses(raw_sql)
    if clauses:
        filter_value = '；'.join(('来源 WHERE' if len(clauses) == 1 else f'来源 WHERE {index + 1}') + '：' + clause
                                 for index, clause in enumerate(clauses))
        status = 'unknown' if templated else 'found'
        if templated:
            filter_value += '（含 Metabase 参数，运行时取值未解析）'
        facts.append(_fact('filters', '过滤条件', filter_value, status, basis))
    elif tree is not None:
        value = '未发现 WHERE 过滤条件'
        if templated:
            value = '未发现静态 WHERE 条件；模板参数可能另有过滤'
        facts.append(_fact('filters', '过滤条件', value, 'not_found' if not templated else 'unknown', basis))
    else:
        facts.append(_fact('filters', '过滤条件', '当前证据未能解析过滤条件', 'unknown', basis))

    scopes = list(traverse_scope(tree)) if tree is not None else []

    temporal = []
    group_labels = []
    derived_aliases = set()
    for scope in scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        derived_aliases.update(projection.alias.casefold() for projection in select.expressions
                               if isinstance(projection, exp.Alias) and projection.alias)
        for column in select.find_all(exp.Column):
            if column.name.casefold() != 'data_dt' and re.search(r'(^|_)(time|date|dt)$', column.name.casefold()):
                temporal.append(column)
        group = select.args.get('group')
        if group is None:
            continue
        projections = list(select.expressions)
        for expression in group.expressions:
            resolved = expression
            if isinstance(expression, exp.Literal) and expression.is_int:
                ordinal = int(expression.this)
                if 1 <= ordinal <= len(projections):
                    resolved = projections[ordinal - 1]
            alias = resolved.alias if isinstance(resolved, exp.Alias) else ''
            label = alias or resolved.sql(dialect='spark')
            group_labels.append(label)

    # Prefer base time columns such as order_time over derived aliases such as dt.
    temporal = [column for column in temporal if column.name.casefold() not in derived_aliases]
    base_temporal = [column for column in temporal if column.table]
    temporal = base_temporal or temporal
    if temporal:
        time_names = '、'.join(dict.fromkeys(col.name for col in temporal))
        event_value = time_names + '（在查询条件或日期转换中出现；业务时间含义待核实）'
        facts.append(_fact('event_time', '业务时间字段', event_value, 'unknown', basis))
    else:
        facts.append(_fact('event_time', '业务时间字段', '当前证据未明确业务时间字段', 'unknown', basis))

    top_scope = scopes[-1] if scopes else None
    top_select = top_scope.expression if top_scope is not None else None
    top_group = top_select.args.get('group') if isinstance(top_select, exp.Select) else None
    group_labels = []
    if top_group is not None and isinstance(top_select, exp.Select):
        projections = list(top_select.expressions)
        for expression in top_group.expressions:
            resolved = expression
            if isinstance(expression, exp.Literal) and expression.is_int:
                ordinal = int(expression.this)
                if 1 <= ordinal <= len(projections): resolved = projections[ordinal - 1]
            group_labels.append(resolved.alias if isinstance(resolved, exp.Alias) else resolved.sql(dialect='spark'))
    group_labels = list(dict.fromkeys(group_labels))
    if group_labels:
        grain_value = '按维度分组：' + '、'.join(group_labels) + '（查询分组已提取，业务统计粒度仍需核实）'
        grain_status = 'unknown'
    elif tree is not None:
        grain_value, grain_status = '未发现 GROUP BY；聚合结果对应的业务粒度待核实', 'unknown'
    else:
        grain_value, grain_status = '当前证据未能解析统计粒度', 'unknown'
    facts.append(_fact('grain', '统计粒度', grain_value, grain_status, basis))
    unit = lineage.get('unit')
    facts.append(_fact('unit', '单位', unit or '来源证据未说明单位', 'found' if unit else 'unknown', basis))
    return facts
