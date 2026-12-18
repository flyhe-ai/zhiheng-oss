"""Actual BSL compilation in a disposable process; never accepts arbitrary SQL or paths."""
from __future__ import annotations
import copy
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from semantic_platform import engine as base

def serialize(value):
    if isinstance(value, Decimal): return str(value)
    if isinstance(value, (date, datetime)): return value.isoformat()
    raise TypeError(type(value).__name__)

def check_definition(definition):
    original = base.load_model()
    metric = definition['id']
    if metric not in original['metrics']:
        raise ValueError('首版仅支持已登记的五个资金指标。')
    if definition.get('op') not in {'filtered_count','filtered_sum','difference'}:
        raise ValueError('不支持的计算方式。')
    if definition['op'] in {'filtered_count','filtered_sum'} and definition.get('direction') not in {'支付成功','退款成功'}:
        raise ValueError('资金方向必须明确。')
    if definition['op'] == 'difference':
        if definition.get('left') not in original['metrics'] or definition.get('right') not in original['metrics']:
            raise ValueError('派生指标必须引用已登记指标。')
        if metric in {definition['left'],definition['right']}:
            raise ValueError('指标依赖不能引用自身。')
    for key in ['label','definition','owner']:
        if not isinstance(definition.get(key),str) or not definition[key].strip() or len(definition[key])>3000:
            raise ValueError(f'{key} 不能为空或超过长度限制。')
    if definition.get('unit') != original['metrics'][metric]['unit']:
        raise ValueError('改变单位需要重新确认数据与独立基准，首版不可直接发布。')
    count_unit=original['metrics'][metric]['unit']=='笔'
    if definition['op']=='filtered_count' and not count_unit or definition['op']=='filtered_sum' and count_unit:
        raise ValueError('计算方式与计量单位不一致。')
    if definition['op']=='difference' and any(original['metrics'][d]['unit']!=definition['unit'] for d in [definition['left'],definition['right']]):
        raise ValueError('相减指标的计量单位必须一致。')
    return definition

def run_query(definitions, request):
    model, rows, metadata = base.load_archive()
    model = copy.deepcopy(model)
    for definition in definitions:
        check_definition(definition)
        model['metrics'][definition['id']] = definition
    metrics = request.get('metrics') or list(model['metrics'])
    dims = request.get('dimensions', ['fund_date'])
    if len(metrics)!=len(set(metrics)) or not set(metrics)<=model['metrics'].keys():
        raise ValueError('未登记或重复的指标。')
    if len(dims)!=len(set(dims)) or not set(dims)<=model['dimensions'].keys():
        raise ValueError('未登记或重复的维度。')
    start=date.fromisoformat(request.get('start') or str(metadata['date_min']))
    end=date.fromisoformat(request.get('end') or str(metadata['date_max']))
    if start>end or start<metadata['date_min'] or end>metadata['date_max']:
        raise ValueError('日期超出历史覆盖范围 2026-10-09 至 2026-10-13，不补零。')
    filters=request.get('filters') or {}
    if not set(filters)<=set(model['dimensions'])-{'fund_date'}:
        raise ValueError('筛选维度未登记。')
    for key, values in filters.items():
        if not isinstance(values,list) or not values or not set(values)<={r[key] for r in rows}:
            raise ValueError('筛选值不在归档数据范围。')
    matched=[r for r in rows if start<=r['fund_date']<=end and all(r[key] in values for key,values in filters.items())]
    with base.semantic_connection(rows,model) as (con,table):
        table=table.filter(lambda t:(t.fund_date>=start)&(t.fund_date<=end))
        for key,values in filters.items():
            table=table.filter(lambda t,col=key,vals=values:t[col].isin(vals))
        result=table.group_by(*dims).aggregate(*metrics) if dims else table.aggregate(*metrics)
        sql=base.checked_sql(result.to_sql())
        cursor=con.con.execute(sql)
        columns=[c[0] for c in cursor.description]
        records=[dict(zip(columns,row)) for row in cursor.fetchall()]
        records.sort(key=lambda r:tuple(str(r[k]) for k in dims))
    return {'rows':records if matched else [],'data_state':'available' if matched else 'no_data',
        'matched_rows':len(matched),'sql':sql,'metadata':metadata,'request':request,
        'engine':'Boring Semantic Layer 0.3.18 / Ibis 11 / DuckDB 2', 'production_ready':False,
        'source_manifest':base.verify_sources(),'scope':'historical_replay'}

def validate(definitions):
    model=base.load_model()
    baseline=json.loads((ROOT/model['baseline']).read_text())
    dims=['fund_date','client','platform','shop','funder']
    actual=run_query(definitions,{'metrics':list(model['metrics']),'dimensions':dims})
    total=run_query(definitions,{'metrics':list(model['metrics']),'dimensions':[]})
    keys=lambda r:tuple(str(r[k]) for k in dims)
    got={keys(r):r for r in actual['rows']}
    expected={}
    for row in baseline['rows']:
        key=(row['资金日期'],row['调用方ID'],f"{row['平台名称']} [{row['平台ID']}]",
             f"{row['店铺名称']} [{row['调用方ID']}/{row['平台ID']}/{row['店铺ID']}]",f"{row['资方名称']} [{row['资方ID']}]")
        if key in expected: raise ValueError('独立基准出现重复分组。')
        expected[key]=row
    if set(got)!=set(expected):raise ValueError('实际与独立日报的分组集合不一致。')
    checks=[]
    for key,row in expected.items():
        for metric,spec in model['metrics'].items():
            want=Decimal(str(row[spec['label']])); value=Decimal(str(got[key][metric]))
            checks.append({'group':key[0], 'metric_id':metric,'label':spec['label'],'expected':str(want),
                'actual':str(value),'difference':str(value-want),'passed':value==want})
    for metric,spec in model['metrics'].items():
        want=sum(Decimal(str(r[spec['label']])) for r in expected.values()); value=Decimal(str(total['rows'][0][metric]))
        checks.append({'group':'合计','metric_id':metric,'label':spec['label'],'expected':str(want),
            'actual':str(value),'difference':str(value-want),'passed':value==want})
    return {'checks':checks,'passed':all(r['passed'] for r in checks),'count':len(checks),
        'passed_count':sum(r['passed'] for r in checks),'sql':actual['sql'],'totals':total['rows'][0],
        'source_manifest':actual['source_manifest'],'metadata':actual['metadata'],'scope':'historical_replay'}

if __name__=='__main__':
    try:
        command=json.load(sys.stdin)
        result=validate(command['definitions']) if command['kind']=='validation' else run_query(command['definitions'],command['query'])
        print(json.dumps({'ok':True,'result':result},ensure_ascii=False,default=serialize))
    except Exception as exc:
        print(json.dumps({'ok':False,'error':str(exc)[:600]},ensure_ascii=False))
        sys.exit(1)
