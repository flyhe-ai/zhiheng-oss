"""Versioned reviewable warehouse packages; production writes are never executed here."""
import json
import time
import re
from decimal import Decimal
from fastapi import Request
from pydantic import BaseModel,ConfigDict,Field
from .metric_queries import MetricRequest
from .semantic_registry import digest
from .kb.service import Problem,encoded,uid,audit
from .warehouse import WarehouseError


class DevelopmentPlan(BaseModel):
    model_config=ConfigDict(extra='forbid')
    question:str=Field(min_length=5,max_length=3000)
    target_table:str=Field(pattern=r'^dws_ec\.dws_[a-z][a-z0-9_]{1,90}$')
    query:MetricRequest
    idempotency_key:str=Field(min_length=8,max_length=100)


class ValidatePlan(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_hash:str=Field(min_length=64,max_length=64)


class ApprovePlan(ValidatePlan):
    reason:str=Field(min_length=5,max_length=1000)


def report_sql(plan):
    queries=plan['queries'];dims=plan['request']['dimension_ids']
    def combined(col,count):
        refs=['m'+str(i)+'.'+col for i in range(count)]
        return refs[0] if count==1 else 'COALESCE('+', '.join(refs)+')'
    columns=[combined('business_date',len(queries))+' AS business_date']
    columns += [combined('d'+str(i),len(queries))+' AS d'+str(i) for i in range(len(dims))]
    columns += ['m'+str(i)+'.value AS metric_'+str(i) for i in range(len(queries))]
    sql='SELECT '+('\n     ,'.join(columns))
    for index,q in enumerate(queries):
        aggregate=q['sql'].split('\nORDER BY ')[0]
        if index==0:sql+='\nFROM (\n'+aggregate+'\n) m0'
        else:
            on=[combined('business_date',index)+' = m'+str(index)+'.business_date']
            on += [combined('d'+str(i),index)+' <=> m'+str(index)+'.d'+str(i) for i in range(len(dims))]
            sql+='\nFULL OUTER JOIN (\n'+aggregate+'\n) m'+str(index)+'\n  ON '+('\n AND '.join(on))
    return sql+'\nLIMIT 501'


class SemanticDevelopment:
    def __init__(self,queries,retrieval):
        self.queries,self.retrieval,self.store=queries,retrieval,queries.store
        with self.store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_development_packages(id TEXT PRIMARY KEY,
              actor_id TEXT NOT NULL,request_hash TEXT NOT NULL,content_hash TEXT NOT NULL,payload TEXT NOT NULL,
              state TEXT NOT NULL,validation TEXT,created REAL NOT NULL,idempotency_key TEXT,
              UNIQUE(actor_id,idempotency_key))''')
            if 'attempt_token' not in {r['name'] for r in db.execute('PRAGMA table_info(kp_development_packages)')}:
                db.execute('ALTER TABLE kp_development_packages ADD COLUMN attempt_token TEXT')
            if 'approval' not in {r['name'] for r in db.execute('PRAGMA table_info(kp_development_packages)')}:
                db.execute('ALTER TABLE kp_development_packages ADD COLUMN approval TEXT')
            db.execute("UPDATE kp_development_packages SET state='outcome_unknown' WHERE state='validating'")

    def get(self,key,actor):
        self.queries.registry.authorize(actor)
        row=self.store.one('SELECT * FROM kp_development_packages WHERE id=? AND actor_id=?',(key,actor['id']))
        if not row:raise Problem('开发任务包不存在。',404)
        value=json.loads(row['payload'])
        if digest(value)!=row['content_hash']:raise Problem('开发任务包摘要损坏。',409)
        self.queries.guard(value['query_plan'],actor)
        return value|{'id':key,'content_hash':row['content_hash'],'state':row['state'],
            'validation':json.loads(row['validation']) if row['validation'] else None,
            'approval':json.loads(row['approval']) if row['approval'] else None,'published':False,'executed':False}

    def approve(self,key,body,actor):
        self.queries.registry.authorize(actor,True);value=self.get(key,actor)
        if body.expected_hash!=value['content_hash'] or value['state'] not in {'validated','approved'} or value['validation']['state']!='succeeded':
            raise Problem('仅同一摘要且已独立验数通过的方案可以审核。',409)
        receipt={'actor':actor['username'],'reason':body.reason,'content_hash':body.expected_hash,'created':time.time()}
        with self.store.transaction() as db:
            db.execute("UPDATE kp_development_packages SET state='approved',approval=? WHERE id=? AND state IN ('validated','approved')",(encoded(receipt),key))
            audit(db,actor['username'],'development.approved',key,{'warehouse_writes':0,'reason':body.reason})
        return self.get(key,actor)

    def records(self,actor,records):
        result=[];lookup={r['id']:r for r in records}
        for row in self.store.rows("SELECT * FROM kp_development_packages WHERE state='approved' ORDER BY created"):
            if row['actor_id']!=actor['id']:continue
            value=json.loads(row['payload']);queries=value['query_plan']['queries']
            hashes={q['metric_id']:q['record_hash'] for q in queries}
            if any(k not in lookup or digest(lookup[k])!=sha for k,sha in hashes.items()):continue
            evidence=[]
            for key in hashes:evidence.extend(lookup[key]['evidence'])
            result.append({'id':'development:'+row['id'],'kind':'rule','name':value['question'],
                'definition':{'description':'已核验且审核的开发经验；新执行仍需绑定当前版本生成方案',
                    'target_table':value['target_table'],'artifacts':value['artifacts'],'validation':json.loads(row['validation']),
                    'review':json.loads(row['approval']),'tested_release':value['query_plan']['binding'],'warehouse_writes':0},
                'maturity':'confirmed','queryable':False,'executable':False,'evidence':evidence,
                'depends_on':sorted(hashes),'dependency_hashes':hashes,'development_package':row['id'],'package_hash':row['content_hash']})
        return result

    def guard_record(self,record):
        row=self.store.one('SELECT state,content_hash FROM kp_development_packages WHERE id=?',(record['development_package'],))
        if not row or row['state']!='approved' or row['content_hash']!=record['package_hash']:
            raise Problem('开发经验的验数或审核依据已失效。',409)

    def create(self,body,actor):
        self.queries.registry.authorize(actor,True)
        plan=self.queries.preview(body.query,actor)
        request_hash=digest(body.model_dump(exclude={'idempotency_key'}))
        old=self.store.one('SELECT id,request_hash FROM kp_development_packages WHERE actor_id=? AND idempotency_key=?',(actor['id'],body.idempotency_key))
        if old:
            if old['request_hash']!=request_hash:raise Problem('开发幂等键已用于其他需求。',409)
            return self.get(old['id'],actor)
        context=self.retrieval.retrieve(body.question,actor,plan['binding']['release_id'],10)
        sql=report_sql(plan)
        columns=['business_date STRING']+['d'+str(i)+' STRING' for i in range(len(plan['request']['dimension_ids']))]
        columns += ['metric_'+str(i)+(' DECIMAL(38,'+str(q['spec'].get('scale',2))+')' if q['spec']['aggregation']=='sum' else ' BIGINT') for i,q in enumerate(plan['queries'])]
        header='-- 任务：'+body.question.replace('\n',' ').replace('\r',' ')+'\n-- 状态：待审草稿；未创建表、写数仓或发布调度\n-- 语义发布：'+plan['binding']['release_id']+'\n-- 业务日期：'+plan['request']['start']+' 至 '+plan['request']['end']+'；来源快照：'+plan['request']['partition']+'\n-- 每个事实先聚合再关联；NULL保持，不按商品行重复计款\n'
        ddl='CREATE TABLE IF NOT EXISTS '+body.target_table+' (\n    '+('\n   ,'.join(columns))+"\n)\nPARTITIONED BY (dt STRING)\nSTORED AS ORC;\n\n"
        insert='INSERT OVERWRITE TABLE '+body.target_table+"\nPARTITION (dt='${yesterdayiso}')\n"+sql.rsplit('\nLIMIT ',1)[0]+';\n'
        acceptance={'required':['事实身份唯一与完整','事实先聚合后关联','各指标关联前后金额守恒','退款独有分组保留',
            'NULL和空集不补零','负数与金额精度','时间边界/快照一致','维度身份一致'],
            'column_mapping':{q['metric_id']:'metric_'+str(i) for i,q in enumerate(plan['queries'])},
            'warning':'源数据逐事实聚合对账，不代表独立业务系统审计；生产发布另需授权。'}
        schedule={'state':'draft','deployed':False,'target':body.target_table,'type':'local_review_only',
            'parameters':{'yesterdayiso':'target_partition','business_start':plan['request']['start'],
                'business_end':plan['request']['end'],'source_snapshot':plan['request']['partition']},
            'dependencies':[q['spec']['table'] for q in plan['queries']],
            'gates':['来源分区就绪','独立对账通过','业务审核','生产操作授权'],
            'notice':'本包固定回填日期与来源快照，不能直接作为每日滚动调度；每日参数化需另审。'}
        value={'question':body.question,'target_table':body.target_table,'query_plan':plan,'context':context,
            'report_sql':sql,'artifacts':{'warehouse.sql':header+ddl+insert,'acceptance.json':encoded(acceptance),'schedule.json':encoded(schedule)},
            'created':time.time(),'notice':'生成待审SQL/验收/调度包；验证只执行SELECT。'}
        sha=digest(value);key='pkg_'+uid()
        with self.store.transaction() as db:
            db.execute("INSERT INTO kp_development_packages(id,actor_id,request_hash,content_hash,payload,state,created,idempotency_key) VALUES (?,?,?,?,?,'draft',?,?)",(key,actor['id'],request_hash,sha,encoded(value),value['created'],body.idempotency_key))
            audit(db,actor['username'],'development.packaged',key,{'release_id':plan['binding']['release_id']})
        return self.get(key,actor)

    def validate(self,key,body,actor,session_token=None,conversation_id=None):
        self.queries.registry.authorize(actor,True)
        value=self.get(key,actor);plan=value['query_plan']
        if body.expected_hash!=value['content_hash']:raise Problem('开发方案摘要已改变。',409)
        if value['state']=='validated':return value
        attempt=uid()
        with self.store.transaction() as db:
            changed=db.execute("UPDATE kp_development_packages SET state='validating',attempt_token=? WHERE id=? AND state IN ('draft','failed')",(attempt,key))
            if changed.rowcount!=1:raise Problem('验证已运行或结果未知；不能自动重放。',409)
        result={'state':'succeeded','started':time.time(),'independent_aggregate_queries':0,'report_queries':0,'warehouse_writes':0,
            'matched_groups':0,'source_totals':{}}
        try:
            from .metric_queries import MetricRequest
            request=MetricRequest(**plan['request'],release_id=plan['binding']['release_id'],expected_plan_hash=plan['plan_hash'],idempotency_key='development:'+key)
            run=self.queries.enqueue_human(request,actor,session_token,conversation_id or 'development-validation:'+key)
            # Runs retain their own queue/credential evidence. Never re-execute a completed query.
            if run['state']=='queued':
                self.queries.step(run['id']);run=self.queries.get(run['id'],actor)
            deadline=time.monotonic()+60
            while run['state']=='running' and time.monotonic()<deadline:
                time.sleep(.05);run=self.queries.get(run['id'],actor)
            if run['state']!='succeeded':raise Problem('逐事实独立查询未成功：'+str(run.get('error') or run['state']),409)
            result['aggregate_run_id']=run['id'];result['independent_aggregate_queries']=run['result']['query_count']
            self.queries.guard(plan,actor,True,run['id'])
            tables=sorted({q['spec']['table'] for q in plan['queries']})
            rows=self.queries.warehouse.execute_governed(value['report_sql'],tables,lambda:False)
            result['report_queries']=1
            if len(rows)>500:raise Problem('报表验证超出结果上限。',409)
            def group(r):return (str(r['business_date']),tuple(None if r['d'+str(i)] is None else str(r['d'+str(i)]) for i in range(len(plan['request']['dimension_ids']))))
            actual={}
            for row in rows:
                g=group(row)
                if g in actual:raise Problem('报表出现重复分组。',409)
                values={q['metric_id']:None if row['metric_'+str(i)] is None else str(Decimal(str(row['metric_'+str(i)]))) for i,q in enumerate(plan['queries'])}
                actual[g]=values
            expected={}
            for row in run['result']['rows']:
                g=(row['business_date'],tuple(row['dimensions'][d] for d in plan['request']['dimension_ids']))
                expected[g]={k:None if v is None else str(Decimal(str(v))) for k,v in row['metrics'].items()}
            if actual!=expected:raise Problem('多表报表和逐事实独立结果不一致。',409)
            if not expected:
                result['state']='no_data'
                result['error']='同范围返回空集；未将空结果当作业务对账通过。'
            self.queries.guard(plan,actor,True,run['id'])
            for q in plan['queries']:
                keyid=q['metric_id'];values=[Decimal(r[keyid]) for r in expected.values() if r[keyid] is not None]
                result['source_totals'][keyid]=str(sum(values)) if values else None
            result['matched_groups']=len(expected);state='validated' if expected else 'needs_data'
        except Exception as exc:
            result['state']=exc.state if isinstance(exc,WarehouseError) else 'failed'
            result['error']=str(exc) if isinstance(exc,(Problem,WarehouseError)) else '开发结果验证失败；未交付未经核验的结果。'
            state='outcome_unknown' if result['state']=='outcome_unknown' else 'failed'
        result['finished']=time.time()
        with self.store.transaction() as db:db.execute("UPDATE kp_development_packages SET state=?,validation=? WHERE id=? AND state='validating' AND attempt_token=?",(state,encoded(result),key,attempt))
        return self.get(key,actor)


def install_semantic_development(app,queries,retrieval,user):
    service=SemanticDevelopment(queries,retrieval);app.state.semantic_development=service
    root='/api/semantic/v1/development/plans'
    @app.post(root)
    def create(body:DevelopmentPlan,request:Request):return service.create(body,user(request,{'admin','reviewer'}))
    @app.get(root+'/{key}')
    def detail(key:str,request:Request):return service.get(key,user(request))
    @app.post(root+'/{key}/validate')
    def validate(key:str,body:ValidatePlan,request:Request):
        return service.validate(key,body,user(request,{'admin','reviewer'}),request.cookies.get('zhoss_session'))
    @app.post(root+'/{key}/approve')
    def approve(key:str,body:ApprovePlan,request:Request):return service.approve(key,body,user(request,{'admin','reviewer'}))
    queries.registry.development=service
    return service
