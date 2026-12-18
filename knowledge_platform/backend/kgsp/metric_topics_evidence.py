"""Small previews of frozen predicates. Full query analysis belongs to candidate detail."""
from __future__ import annotations

import json
import re

from sqlglot import Dialect
from sqlglot.errors import SqlglotError

from .metric_evidence import FilterAnalysis
from .metric_filter_mbql import MbqlFilters
from .metric_filter_sql import formula_conditions


SQL_PREVIEW = 3072
_CLAUSE_END = {'GROUP_BY', 'ORDER_BY', 'HAVING', 'QUALIFY', 'LIMIT', 'UNION', 'INTERSECT',
               'EXCEPT', 'WINDOW', 'DISTRIBUTE_BY', 'SORT_BY', 'SEMICOLON'}


def display(value):
    if value is None:
        return ''
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _short(value, limit):
    value = str(value).strip()
    return value if len(value) <= limit else value[:limit - 1] + '…'


def sql_preview(head, dialect):
    """Token offsets preserve the original predicate. Do not interpret a truncated query as complete."""
    if not head:
        return {}
    try:
        tokens = Dialect.get_or_raise(dialect or 'spark').tokenize(head)
    except (ValueError, SqlglotError):
        # Prefix can end inside a literal or comment. Only retry the preceding complete lines.
        head, _, _ = head.rpartition('\n')
        try:
            tokens = Dialect.get_or_raise(dialect or 'spark').tokenize(head)
        except (ValueError, SqlglotError):
            return {}
    facts = {}
    depth = 0
    for i, token in enumerate(tokens):
        kind = token.token_type.name
        if kind == 'L_PAREN':
            depth += 1
        elif kind == 'R_PAREN':
            depth -= 1
        if kind not in {'WHERE', 'GROUP_BY'} or kind in facts or (kind == 'GROUP_BY' and depth):
            continue
        nested = 0
        stop = len(head)
        for end in tokens[i + 1:]:
            name = end.token_type.name
            if not nested and (name in _CLAUSE_END or name == 'R_PAREN'):
                stop = end.start
                break
            nested += (name == 'L_PAREN') - (name == 'R_PAREN')
        snippet = head[token.end + 1:stop].strip()
        if snippet:
            facts[kind] = _short(snippet, 220)
    return facts


def analysis_summary(analysis):
    parts = []
    labels = {'where': '筛选', 'having': '聚合后筛选', 'metric': '度量计入',
              'definition': '计算分支', 'join': '关联', 'parameter': '参数'}
    for rule in analysis.get('rules', []):
        expr = rule.get('expression')
        if expr:
            parts.append(labels.get(rule.get('kind'), '原文') + ' ' + _short(expr, 200))
        if len(parts) == 3:
            break
    if parts:
        return ' ｜ '.join(parts)
    if analysis.get('status') == 'none':
        return '本版冻结查询未发现过滤条件'
    return '当前证据未能确定过滤条件'


def page_facts(lineage, sql_head, mbql_filter):
    """Only for the returned page; inputs exclude complete report evidence and source files."""
    preview = sql_preview(sql_head, lineage.get('dialect')) if sql_head else {}
    summary = FilterAnalysis()
    for rule in lineage.get('filters') or ():
        value = rule.get('condition') if isinstance(rule, dict) else rule
        if isinstance(value, str) and value.strip():
            summary.add('where', '来源定义', value)
    if preview.get('WHERE'):
        summary.add('where', '原文片段', preview['WHERE'])
    measure = lineage.get('formula')
    mbql = MbqlFilters(summary, lineage.get('fields') or [])
    if mbql_filter or isinstance(measure, list):
        try:
            if mbql_filter:
                mbql.predicate('where', '首个来源筛选', json.loads(mbql_filter))
            if isinstance(measure, list):
                mbql.metric(measure, '当前度量')
        except (ValueError, TypeError, RecursionError):
            pass
    elif isinstance(measure, str) and re.search(r'\b(case|if|filter)\b', measure, re.I):
        formula_conditions(measure, summary)
    if summary.rules:
        filters = '原证据节选 · ' + analysis_summary(summary.result())
    else:
        filters = '摘要未定位过滤条件，需核对完整来源证据'
    return filters, ('原文 GROUP BY ' + preview['GROUP_BY']) if 'GROUP_BY' in preview else ''
