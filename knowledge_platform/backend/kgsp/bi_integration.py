"""Read-only BI definition reconciliation and reviewable version-bound report packages."""
import json
import time
from decimal import Decimal
import httpx
from fastapi import Request
from pydantic import BaseModel,ConfigDict,Field
from .metric_queries import MetricRequest
from .semantic_development import report_sql,DevelopmentPlan,ValidatePlan
from .semantic_registry import digest
from .source_connectors import sql_lineage
from .kb.service import Problem,encoded,uid


class BindingRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    object_id:str=Field(max_length=100)
    query:MetricRequest
    idempotency_key:str=Field(min_length=8,max_length=100)


class ReconcileRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_plan_hash:str=Field(min_length=64,max_length=64)
    idempotency_key:str=Field(min_length=8,max_length=100)


def canonical(sql):
    import sqlglot
    from sqlglot import exp
    try:
        trees=sqlglot.parse(sql,read='spark')
        if len(trees)!=1 or not isinstance(trees[0],exp.Select) or trees[0].find(exp.With):return None
        return trees[0].sql(dialect='spark',normalize=True,pretty=False)
    except Exception:return None


class BIIntegration:
    def __init__(self,queries,ingestion,development):
        self.queries,self.ingestion,self.development,self.store=queries,ingestion,development,queries.store
        with self.store.connect() as db:db.execute('''CREATE TABLE IF NOT EXISTS kp_bi_bindings(
            id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL,
            request_hash TEXT NOT NULL,idempotency_key TEXT NOT NULL,UNIQUE(actor_id,idempotency_key))''')
        with self.store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_bi_reconciliations(id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,
                binding_id TEXT NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL,idempotency_key TEXT NOT NULL,
                UNIQUE(actor_id,binding_id,idempotency_key))''')
            db.execute("UPDATE kp_bi_reconciliations SET state='outcome_unknown' WHERE state='running'")

    def remote(self,source_id,path,actor,body=None):
        _,cfg=self.ingestion.source(source_id,actor,enabled=True)
        config=json.loads(cfg['config']);credential=self.ingestion.credentials.get(source_id)
        if not credential:raise Problem('Metabase凭据不可用。',409)
        try:
            with httpx.Client(transport=self.ingestion.transport,timeout=90,trust_env=False,follow_redirects=False) as client:
                with client.stream('POST' if body is not None else 'GET',config['base_url']+'/api/'+path,
                    headers={'X-API-Key':credential},json=body) as response:
                    if response.status_code!=200:raise Problem('Metabase只读请求未确认成功（HTTP '+str(response.status_code)+'）；未自动重试。',502)
                    raw=bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw)>10_000_000:raise Problem('Metabase响应超过10MB。',413)
                value=json.loads(raw,parse_float=Decimal)
                if not isinstance(value,dict):raise ValueError()
                return value
        except Problem:raise
        except Exception:raise Problem('Metabase只读请求结果未知，未自动重试。',503) from None

    def engine(self,obj,card,actor):
        dataset=card.get('normalized_query') or card.get('dataset_query') or {}
        key=dataset.get('database') or card.get('database_id')
        if type(key) is not int or key<=0:return None,None,None
        value=self.remote(obj['source_id'],'database/'+str(key),actor)
        if value.get('id')!=key or not isinstance(value.get('engine'),str):raise Problem('Metabase数据库身份或引擎信息无效。',502)
        engine=value['engine'];dialect={'starburst':'trino','presto-jdbc':'trino','presto':'trino','trino':'trino',
            'spark':'spark','sparksql':'spark','postgres':'postgres'}.get(engine)
        return key,engine,dialect

    def source(self,key,actor):
        obj=self.ingestion.object(key,actor);source,cfg=self.ingestion.source(obj['source_id'],actor,enabled=True)
        if cfg['provider']!='metabase' or obj['availability']!='current' or not obj['versions'] or not obj['versions'][0]['content']:
            raise Problem('BI绑定需当前可读的Metabase卡片定义。',409)
        value=json.loads(obj['versions'][0]['content'])
        if value.get('kind')!='card':raise Problem('仅卡片定义可绑定指标查询。',400)
        return obj,value

    def get(self,key,actor):
        row=self.store.one('SELECT * FROM kp_bi_bindings WHERE id=? AND actor_id=?',(key,actor['id']))
        if not row:raise Problem('BI绑定不存在。',404)
        value=json.loads(row['payload']);obj,card=self.source(value['object_id'],actor)
        if obj['revision_id']!=value['source_revision'] or digest(card)!=value['source_hash']:raise Problem('Metabase定义已变更，请重新比较绑定。',409)
        self.queries.guard(value['query_plan'],actor)
        return value

    def create(self,body,actor):
        self.queries.registry.authorize(actor,True)
        obj,card=self.source(body.object_id,actor);plan=self.queries.preview(body.query,actor)
        request_hash=digest({'object_id':body.object_id,'source_revision':obj['revision_id'],'query':plan['plan_hash']})
        old=self.store.one('SELECT id,request_hash FROM kp_bi_bindings WHERE actor_id=? AND idempotency_key=?',(actor['id'],body.idempotency_key))
        if old:
            if request_hash!=old['request_hash']:raise Problem('BI幂等键范围已变化。',409)
            return self.get(old['id'],actor)
        expected_sql=report_sql(plan);dataset=card.get('normalized_query') or card.get('dataset_query') or {};original=dataset.get('native',{}).get('query','')
        database_id,engine,dialect=self.engine(obj,card,actor)
        converted=None
        if dialect:
            try:
                import sqlglot
                converted=sqlglot.transpile(expected_sql,read='spark',write=dialect,unsupported_level=sqlglot.ErrorLevel.RAISE)[0]
            except Exception:dialect=None
        lineage=card.get('lineage') or {};tables=set(lineage.get('tables',[]));expected={q['spec']['table'] for q in plan['queries']}
        differences=[]
        if tables!=expected:differences.append({'code':'source_tables','existing':sorted(tables),'proposed':sorted(expected),
            'message':'原卡片与拟用指标的来源表不同或未完整解析；若涉及ODS直出，需先审核DWD/DWS建设映射。'})
        equivalent=bool(original and canonical(original) and canonical(original)==canonical(expected_sql))
        if not equivalent:differences.append({'code':'query_shape','message':'原SQL/MBQL与版本化报表未证明等价；需审核聚合粒度、时间、过滤、NULL、单位和维度身份。'})
        if card.get('parameters') or dataset.get('native',{}).get('template-tags'):
            differences.append({'code':'parameter_mapping','message':'现有参数映射需逐项核对，不自动继承日期/租户过滤。'})
            equivalent=False
        key='bi_'+uid();state='requires_modeling' if lineage.get('requires_dwd_dws_modeling') else 'equivalent' if equivalent else 'requires_review'
        package={'name':card.get('name','')+' · 知衡待审','description':'语义发布 '+plan['binding']['release_id']+'；计划摘要 '+plan['plan_hash']+'；固定日期及快照待审包',
            'dataset_query':{'database':database_id,'type':'native','native':{'query':converted or expected_sql}},
            'database_engine':engine,'query_dialect':dialect or 'spark_review_required','remote_executable':bool(dialect),
            'display':card.get('display') or 'table','visualization_settings':{},'parameters':[],
            'zhiheng_binding':{'release':plan['binding'],'source_revision':obj['revision_id'],'request':plan['request'],'plan_hash':plan['plan_hash']}}
        value={'id':key,'object_id':body.object_id,'card_id':card['external_id'],'source_revision':obj['revision_id'],
            'source_hash':digest(card),'query_plan':plan,'state':state,'original_equivalent':equivalent,
            'differences':differences,'report_package':package,'published_to_metabase':False,
            'remote_card_executed':False,'created':time.time(),
            'notice':'已比较定义，未运行远端卡片SQL或发布报表；待审包使用服务端指标契约生成。'}
        with self.store.transaction() as db:db.execute('INSERT INTO kp_bi_bindings VALUES (?,?,?,?,?,?)',
            (key,actor['id'],encoded(value),value['created'],request_hash,body.idempotency_key))
        return self.get(key,actor)

    def reconcile_get(self,key,actor):
        row=self.store.one('SELECT * FROM kp_bi_reconciliations WHERE id=? AND actor_id=?',(key,actor['id']))
        if not row:raise Problem('BI对账回执不存在。',404)
        self.get(row['binding_id'],actor)
        return json.loads(row['payload'])|{'id':key,'state':row['state']}

    def reconcile(self,key,body,actor,session_token=None):
        self.queries.registry.authorize(actor,True);value=self.get(key,actor);plan=value['query_plan'];package=value['report_package']
        if body.expected_plan_hash!=plan['plan_hash']:raise Problem('BI对账计划摘要不一致。',409)
        if not package.get('remote_executable'):raise Problem('该Metabase引擎的金额/NULL兼容性尚未验证；仅提供待审草稿。',409)
        rid='bir_'+uid()
        result={'binding_id':key,'scope':'generated_report_package','remote_card_executed':False,
            'published_to_metabase':False,'warehouse_writes':0,'remote_queries':0,'matched_groups':0,'differences':[],
            'started':time.time(),'binding':plan['binding'],'database_engine':package['database_engine']}
        with self.store.transaction() as db:
            old=db.execute('SELECT id FROM kp_bi_reconciliations WHERE actor_id=? AND binding_id=? AND idempotency_key=?',(actor['id'],key,body.idempotency_key)).fetchone()
            if old:rid=old['id']
            else:db.execute("INSERT INTO kp_bi_reconciliations VALUES (?,?,?,'running',?,?)",(rid,actor['id'],key,encoded(result),body.idempotency_key))
        if old:return self.reconcile_get(rid,actor)
        state='succeeded'
        try:
            local=self.validate(key,actor,session_token,'bi-reconcile:'+key+':'+body.idempotency_key)['development_package']
            if local['state'] not in {'validated','approved'}:raise Problem('本地逐事实与报表对账尚未通过。',409)
            reference=self.queries.get(local['validation']['aggregate_run_id'],actor)['result']['rows']
            obj,card=self.source(value['object_id'],actor)
            fresh=self.remote(obj['source_id'],'card/'+str(value['card_id']),actor)
            if digest(fresh.get('dataset_query',{}))!=digest(card.get('dataset_query',{})):raise Problem('远端卡片定义已变化，请重新采集。',409)
            database_id,engine,dialect=self.engine(obj,card,actor)
            if database_id!=package['dataset_query']['database'] or engine!=package['database_engine']:raise Problem('Metabase数据库引擎已变化。',409)
            self.queries.guard(plan,actor,True,local['validation']['aggregate_run_id'])
            remote=self.remote(obj['source_id'],'dataset',actor,package['dataset_query']);result['remote_queries']=1
            if remote.get('status')!='completed':raise Problem('远端只读报表未确认完成。',503)
            data=remote.get('data',{});rows=data.get('rows');cols=data.get('cols')
            if not isinstance(rows,list) or len(rows)>500 or not isinstance(cols,list):raise Problem('远端报表返回结构或组数无效。',502)
            names=[c.get('name') for c in cols];expected_names=['business_date',*['d'+str(i) for i in range(len(plan['request']['dimension_ids']))],*['metric_'+str(i) for i in range(len(plan['queries']))]]
            if set(names)!=set(expected_names) or len(names)!=len(expected_names):raise Problem('远端报表字段契约不一致。',502)
            actual={};expected={}
            for raw in rows:
                if not isinstance(raw,list) or len(raw)!=len(names):raise Problem('远端报表行结构无效。',502)
                row=dict(zip(names,raw));day=str(row['business_date'])
                if not plan['request']['start']<=day<=plan['request']['end']:raise Problem('远端报表日期越界。',502)
                dims=tuple(None if row['d'+str(i)] is None else str(row['d'+str(i)]) for i in range(len(plan['request']['dimension_ids'])))
                group=(day,dims)
                if group in actual:raise Problem('远端报表分组重复。',502)
                actual[group]={q['metric_id']:None if row['metric_'+str(i)] is None else Decimal(str(row['metric_'+str(i)])) for i,q in enumerate(plan['queries'])}
            for row in reference:
                group=(row['business_date'],tuple(row['dimensions'][d] for d in plan['request']['dimension_ids']))
                expected[group]={k:None if v is None else Decimal(str(v)) for k,v in row['metrics'].items()}
            for group in set(actual)|set(expected):
                if actual.get(group)!=expected.get(group):result['differences'].append({'business_date':group[0],'dimensions':list(group[1]),
                    'warehouse':{k:None if v is None else str(v) for k,v in (expected.get(group) or {}).items()},
                    'metabase':{k:None if v is None else str(v) for k,v in (actual.get(group) or {}).items()}})
            if result['differences']:state='difference'
            else:result['matched_groups']=len(expected)
            self.get(key,actor);self.queries.guard(plan,actor,True,local['validation']['aggregate_run_id'])
        except Exception as exc:
            state='outcome_unknown' if isinstance(exc,Problem) and exc.status==503 else 'failed'
            result['error']=str(exc) if isinstance(exc,Problem) else 'BI结果无法核验；未标记为通过。'
        result['finished']=time.time()
        with self.store.transaction() as db:db.execute("UPDATE kp_bi_reconciliations SET state=?,payload=? WHERE id=? AND state='running'",(state,encoded(result),rid))
        return self.reconcile_get(rid,actor)

    def validate(self,key,actor,session_token=None,conversation_id=None):
        self.queries.registry.authorize(actor,True);value=self.get(key,actor);query=value['query_plan']
        package=self.development.create(DevelopmentPlan(question='核对Metabase待审报表包与已发布指标，卡片 '+str(value['card_id']),
            target_table='dws_ec.dws_bi_review_'+str(value['card_id']),query=MetricRequest(**query['request'],release_id=query['binding']['release_id']),idempotency_key='bi-validation:'+key),actor)
        checked=self.development.validate(package['id'],ValidatePlan(expected_hash=package['content_hash']),actor,
            session_token or '',conversation_id or 'bi-validation:'+key)
        return {'binding_id':key,'scope':'generated_package_only','original_equivalent':value['original_equivalent'],
            'development_package':checked,'remote_card_executed':False,'published_to_metabase':False}


def install_bi(app,queries,ingestion,development,user):
    service=BIIntegration(queries,ingestion,development);app.state.bi=service
    root='/api/semantic/v1/bi/bindings'
    @app.post(root)
    def create(body:BindingRequest,request:Request):return service.create(body,user(request,{'admin','reviewer'}))
    @app.get(root+'/{key}')
    def get(key:str,request:Request):return service.get(key,user(request))
    @app.post(root+'/{key}/validate')
    def validate(key:str,request:Request):
        return service.validate(key,user(request,{'admin','reviewer'}),request.cookies.get('zhoss_session'),'bi-validation:'+key)
    @app.post(root+'/{key}/reconcile')
    def reconcile(key:str,body:ReconcileRequest,request:Request):
        return service.reconcile(key,body,user(request,{'admin','reviewer'}),request.cookies.get('zhoss_session'))
    @app.get('/api/semantic/v1/bi/reconciliations/{key}')
    def reconciliation(key:str,request:Request):return service.reconcile_get(key,user(request,{'admin','reviewer'}))
    return service
