"""Independent literal business examples, never supplied to the model."""
from datetime import date,timedelta
from decimal import Decimal
import re

import duckdb
from pydantic import BaseModel,ConfigDict,Field
from sqlglot import exp,parse,transpile


class Relation(BaseModel):
    model_config=ConfigDict(extra='forbid')
    source_id:str
    target_id:str
    predicate:str
    evidence_ids:list[str]=Field(max_length=20)


class Plan(BaseModel):
    model_config=ConfigDict(extra='forbid')
    intent:str=Field(min_length=1,max_length=3000)
    metric_id:str
    clarifications:list[str]=Field(max_length=20)
    evidence_ids:list[str]=Field(max_length=30)
    steps:list[str]=Field(min_length=1,max_length=12)
    sql:str=Field(min_length=1,max_length=20000)
    relations:list[Relation]=Field(min_length=1,max_length=20)


def sql_errors(sql):
    try:
        statements=parse(sql,read='spark')
        if len(statements)!=1 or not isinstance(statements[0],exp.Select):return ['只允许单条SELECT']
        tree=statements[0]
        if any(tree.find(cls) for cls in [exp.With,exp.Join,exp.Subquery,exp.Union,exp.Window,exp.Into]):
            return ['当前不接受CTE、关联、子查询、集合操作、窗口或写入目标']
        tables=list(tree.find_all(exp.Table))
        if len(tables)!=1 or '.'.join(p.name for p in tables[0].parts).lower()!='dws_ec.dws_trade_order_detail':
            return ['来源表超出受控范围']
        columns={c.name.lower() for c in tree.find_all(exp.Column)}
        if not columns<={'order_time','order_amt','order_create_type','data_dt','business_date','value'}:
            return ['引用未登记字段']
        for fn in tree.find_all(exp.Func):
            if not isinstance(fn,(exp.Sum,exp.Cast,exp.TryCast,exp.Substring,exp.Paren,exp.And,exp.Or,exp.Not)):
                return ['包含当前未允许的函数']
        if [item.alias_or_name.lower() for item in tree.expressions]!=['business_date','value']:
            return ['查询须输出business_date和value两列']
        if not tree.args.get('where') or not tree.args.get('group') or not tree.args.get('order'):
            return ['必须声明日期过滤、日粒度分组和排序']
        limit=tree.args.get('limit')
        if not limit or not isinstance(limit.expression,exp.Literal) or not 1<=int(limit.expression.this)<=32:
            return ['查询结果须限制在1至32行']
        if any(t.args.get('db') or t.args.get('catalog') for t in tree.find_all(exp.Anonymous)):
            return ['不接受外部函数']
        return []
    except Exception:return ['SQL解析失败或超出受控SELECT范围']


def verify_sql(sql,request):
    errors=sql_errors(sql)
    if errors:return {'passed':False,'sql_errors':errors,'cases':[],'scope':'synthetic_duckdb',
                      'warehouse_queries':0,'note':'安全检查未通过，未执行候选SQL'}
    start=request['start'];end=request['end'];partition=request['partition']
    before=(date.fromisoformat(start)-timedelta(days=1)).isoformat()
    after=(date.fromisoformat(end)+timedelta(days=1)).isoformat()
    old=(date.fromisoformat(partition)-timedelta(days=1)).isoformat()
    # Literal expected answers are authored from the approved GMV semantics,
    # independently of the candidate SQL and its planner.
    scenarios=[
      ('amount_and_exclusions','金额与类型/分区/日期排除',[
        (start+' 10:00:00','10.10',0,partition),(start+' 10:00:00','20.20',0,partition),
        (start+' 12:00:00','5.00',1,partition),(start+' 13:00:00','7.00',2,partition),
        (start+' 10:00:00','999.00',10,partition),(start+' 10:00:00','10.10',0,old),
        (before+' 10:00:00','1000.00',0,partition),(after+' 10:00:00','2000.00',0,partition),
        (start+' 10:00:00',None,0,partition),(start+' 10:00:00','777.00',None,partition)],[(start,'42.30')]),
      ('empty','无数据不补零',[],[]),
      ('negative_amount','保留来源负金额',[(start+' 10:00:00','100.00',0,partition),
          (start+' 11:00:00','-20.00',0,partition)],[(start,'80.00')]),
      ('all_null','全NULL金额保持NULL',[(start+' 10:00:00',None,0,partition)],[(start,None)]),
      ('end_boundary','结束日23:59:59计入',[(end+' 23:59:59','9.99',0,partition),
          (after+' 00:00:00','88.88',0,partition)],[(end,'9.99')]),
    ]
    if start!=end:
        scenarios.append(('multiple_days','多日归属与快照去重',[
            (start+' 00:00:00','10.10',0,partition),(start+' 23:59:59','2.20',0,partition),
            (end+' 00:00:00','30.30',1,partition),(end+' 23:59:59','10.20',2,partition),
            (start+' 00:00:00','10.10',0,old),(end+' 12:00:00','900.00',10,partition)],
            [(start,'12.30'),(end,'40.50')]))
    def rows(values):
        return [{'business_date':str(day),'value':None if amount is None else format(Decimal(str(amount)),'.2f')}
                for day,amount in values]
    checks=[]
    for key,label,data,expected in scenarios:
        actual=[];error=None;passed=False
        try:
            converted=transpile(sql,read='spark',write='duckdb')[0]
            with duckdb.connect(config={'memory_limit':'128MB','threads':1,'enable_external_access':False}) as db:
                db.execute('CREATE SCHEMA dws_ec')
                db.execute('CREATE TABLE dws_ec.dws_trade_order_detail (order_time TIMESTAMP,order_amt DECIMAL(18,2),order_create_type INT,data_dt VARCHAR)')
                if data:db.executemany('INSERT INTO dws_ec.dws_trade_order_detail VALUES (?,?,?,?)',data)
                result=db.execute(converted).fetchall()
            # Compare exact Decimal values before formatting the report.
            normalized=[(str(day),None if value is None else Decimal(str(value))) for day,value in result]
            expected_values=[(day,None if value is None else Decimal(value)) for day,value in expected]
            passed=normalized==expected_values
            actual=rows(result)
        except Exception:error='模拟SQL执行失败或返回列类型不符合契约'
        checks.append({'id':key,'label':label,'expected':rows(expected),'actual':actual,'passed':passed,'error':error})
    return {'passed':all(c['passed'] for c in checks),'sql_errors':[],
            'cases':checks,'scope':'synthetic_duckdb','warehouse_queries':0,
            'note':'实际执行模型SQL；Spark解析后转换至本地DuckDB。样例验数不替代真实数仓与生产验收。'}
