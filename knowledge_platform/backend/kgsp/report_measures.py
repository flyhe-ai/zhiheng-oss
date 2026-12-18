"""Identify report output measures from aggregates, references and explicit chart bindings."""
import re
from sqlglot import parse_one, exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope


def report_measures(query, settings):
    chart_fields = {v for v in [*(settings.get('graph.metrics') or []),
                                settings.get('scalar.field'),settings.get('pie.metric')] if isinstance(v,str)}
    if query.get('type') != 'native':
        stages = query.get('stages') or [query.get('query', {})]
        # A filter or sort stage preserves its input measures. Explicit field
        # selections may hide them; use the plotted fields in that case.
        aggregates = []
        for stage in stages:
            if stage.get('aggregation') or stage.get('fields'):
                aggregates = stage.get('aggregation',[])
        result = []
        for i, agg in enumerate(aggregates):
            options = next((v for v in agg if isinstance(v,dict)), {}) if isinstance(agg,list) else {}
            name = options.get('display-name') or options.get('name') or f'聚合 {i+1}'
            result.append({'name':name, 'expression':agg, 'kind':'mbql_aggregation'})
        return result or [{'name':n,'expression':n,'kind':'chart_measure'} for n in sorted(chart_fields)]

    raw = query.get('native',{}).get('query','')
    raw = re.sub(r'\{\{[^{}]+\}\}', "'__parameter__'",raw).replace('[[','').replace(']]','')
    dialects = ('spark','mysql','trino') if '`' in raw else ('trino','mysql','spark')
    for dialect in dialects:
        try:
            tree = parse_one(raw,read=dialect)
            by_scope = {}
            for scope in traverse_scope(tree):
                result = {}
                upstream = {alias:by_scope.get(src,{}) for alias,src in scope.sources.items() if isinstance(src,Scope)}
                for projection in scope.expression.selects:
                    name = projection.alias_or_name
                    body = projection.this if isinstance(projection,exp.Alias) else projection
                    if body.is_star:
                        for alias, fields in upstream.items():
                            if not getattr(body,'table','') or body.table==alias:result.update(fields)
                        continue
                    if body.find(exp.AggFunc) is not None:
                        kind='aggregate'
                    elif any(col.name in upstream.get(col.table,{}) if col.table else
                             sum(col.name in fields for fields in upstream.values())==1 for col in body.find_all(exp.Column)):
                        kind='derived_measure'
                    elif scope.is_root and name in chart_fields:
                        kind='chart_measure'
                    else:
                        continue
                    output=name or body.sql(dialect=dialect)
                    result[output]={'name':output,'expression':body.sql(dialect=dialect),'kind':kind}
                if getattr(scope,'union_scopes',[]):
                    result=by_scope.get(scope.union_scopes[0],{})
                by_scope[scope]=result
                if scope.is_root:return list(result.values())
        except (SqlglotError,AttributeError,ValueError,RecursionError):
            continue
    return [{'name':n,'expression':n,'kind':'chart_measure'} for n in sorted(chart_fields)]
