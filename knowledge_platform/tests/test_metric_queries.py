"""Multi-fact semantic queries using independently worked warehouse examples."""
import hashlib
import duckdb
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.store import initialize
from kgsp.metric_queries import MetricRequest
from kgsp.semantic_projection import SemanticProjector
from test_semantic_services import remote,activated
from test_governed_models import approved

ROOT='/api/semantic/v1/metrics'


class Facts:
    def __init__(self):self.calls=0;self.extra_orders=[];self.before_execute=None
    def execute_governed(self,sql,tables,cancelled):
        self.calls+=1
        assert not cancelled() and 'WITH ' not in sql.upper()
        if self.before_execute:self.before_execute(cancelled)
        with duckdb.connect() as db:
            db.execute('CREATE SCHEMA dwd_ec')
            db.execute('CREATE TABLE dwd_ec.orders(id VARCHAR,tenant VARCHAR,category VARCHAR,amount VARCHAR,event_time TIMESTAMP,dt VARCHAR)')
            db.execute("INSERT INTO dwd_ec.orders VALUES ('a','t1','c1','10.10','2026-11-10 00:00:00','2026-11-11'),('b','t1','c1','20.20','2026-11-10 12:00:00','2026-11-11'),('a','t2','c2','5.00','2026-11-10 23:59:59','2026-11-11'),('z','t1','c1',NULL,'2026-11-11 00:00:00','2026-11-11')")
            for row in self.extra_orders:db.execute('INSERT INTO dwd_ec.orders VALUES (?,?,?,?,?,?)',row)
            db.execute('CREATE TABLE dwd_ec.refunds(id VARCHAR,tenant VARCHAR,category VARCHAR,amount VARCHAR,event_time TIMESTAMP,dt VARCHAR)')
            db.execute("INSERT INTO dwd_ec.refunds VALUES ('r1','t1','c1','3.00','2026-11-10 10:00:00','2026-11-11'),('r2','t1','c1','2.00','2026-11-10 11:00:00','2026-11-11'),('r3','t1','c3','1.00','2026-11-11 11:00:00','2026-11-11')")
            result=db.execute(sql.replace('<=>','IS NOT DISTINCT FROM'))
            return [dict(zip([c[0] for c in result.description],row)) for row in result.fetchall()]


@pytest.fixture
def client(tmp_path,remote):
    home=tmp_path/'home';store=initialize(home);warehouse=Facts()
    with TestClient(create_app(home,run_workers=False,warehouse=warehouse,
        semantic_projector=SemanticProjector(store,remote[1])),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'metric-admin','password':'metrics-test-password'})
        c.warehouse=warehouse
        yield c


def setup_metrics(client):
    approved(client,'biz:category','dimension',{'description':'业务类目','identity':['category'],
        'field':'category','data_type':'string'})
    for sid,table,name in [('biz:gmv','orders','成交金额'),('biz:refund','refunds','成功退款金额')]:
        approved(client,sid,'metric',{'description':name,'unit':'元','grain':['tenant','id'],
            'time':'event_time','null_policy':'preserve','query':{'table':'dwd_ec.'+table,
            'aggregation':'sum','measure':'amount','event_time':'event_time','partition':'dt',
            'unit':'元','scale':2,'unique_by':['tenant','id'], 'filters':[],
            'dimensions':{'biz:category':{'field':'category','identity':'category'}}}},['biz:category'])
    return activated(client)


def query(client,body,key='metric-example-001'):
    p=client.post(ROOT+'/preview',json=body)
    assert p.status_code==200,p.text
    plan=p.json()
    conversation_id='metric-test-conversation-'+key
    approval=client.post(ROOT+'/approvals',json=body|{'plan_hash':plan['plan_hash'],'conversation_id':conversation_id})
    assert approval.status_code==200,approval.text
    q=client.post(ROOT+'/runs',json=body|{'expected_plan_hash':plan['plan_hash'],'idempotency_key':key,
        'approval_token':approval.json()['approval_token'],'conversation_id':conversation_id})
    assert q.status_code==200,q.text
    client.app.state.metric_queries.step()
    r=client.get(ROOT+'/runs/'+q.json()['id'])
    assert r.status_code==200,r.text
    return r.json()


def test_multifactual_query_preserves_amounts_nulls_and_refund_only_groups(client):
    release=setup_metrics(client)
    body={'metric_ids':['biz:gmv','biz:refund'],'dimension_ids':['biz:category'],
        'start':'2026-11-10','end':'2026-11-11','partition':'2026-11-11','release_id':release['id']}
    result=query(client,body)
    assert result['state']=='succeeded',result
    rows=result['result']['rows']
    by_group={(r['business_date'],r['dimensions']['biz:category']):r['metrics'] for r in rows}
    assert by_group[('2026-11-10','c1')]=={'biz:gmv':'30.30','biz:refund':'5.00'}
    assert by_group[('2026-11-10','c2')]=={'biz:gmv':'5.00','biz:refund':None}
    assert by_group[('2026-11-11','c1')]=={'biz:gmv':None,'biz:refund':None}
    assert by_group[('2026-11-11','c3')]=={'biz:gmv':None,'biz:refund':'1.00'}
    assert result['result']['diagnostics']['biz:gmv']['null_values']==1
    assert result['plan']['binding']['release_id']==release['id']


def test_metric_contract_cannot_hide_dimension_dependency_or_disagree_on_units(client):
    from test_governed_models import evidence
    approved(client,'biz:category','dimension',{'description':'业务类目','identity':['category'],'field':'category','data_type':'string'})
    spec={'table':'dwd_ec.orders','aggregation':'sum','measure':'amount','event_time':'event_time',
        'partition':'dt','unit':'元','scale':2,'unique_by':['tenant','id'],'filters':[],
        'dimensions':{'biz:category':{'field':'category','identity':'category'}}}
    body={'semantic_id':'biz:amount','kind':'metric','name':'测试金额','definition':{
        'description':'以独立样例核对金额','unit':'元','grain':['tenant','id'],'time':'event_time',
        'null_policy':'preserve','query':spec},'evidence_ids':[evidence(client)]}
    r=client.post('/api/semantic/v1/ontology/revisions',json=body)
    assert r.status_code==200,r.text
    assert r.json()['depends_on']==['biz:category']
    bad=client.post('/api/semantic/v1/ontology/revisions',json=body|{'definition':body['definition']|{'unit':'分'}})
    assert bad.status_code==400,bad.text


def test_unknown_dimensions_snapshot_and_unapproved_refunds_are_rejected(client):
    setup_metrics(client)
    body={'metric_ids':['biz:gmv'],'dimension_ids':[],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    for change in [{'metric_ids':['ec_refund_amount']},{'dimension_ids':['unmapped']},
        {'end':'2026-11-12'},{'start':'2026-10-01'},{'metric_ids':['biz:gmv','biz:gmv']},
        {'filters':{'biz:category':['x']}}]:
        r=client.post(ROOT+'/preview',json=body|change)
        assert r.status_code in {400,409},r.text
    result=query(client,body)
    assert result['result']['rows'][0]['metrics']['biz:gmv']=='35.30'
    # Same-key replay returns the receipt and never queries again.
    result2=query(client,body)
    assert result2['id']==result['id'] and client.warehouse.calls==2


def test_scoped_query_token_requires_a_bound_human_approval(client):
    release=setup_metrics(client)
    policy={'release_id':release['id'],'metric_ids':['biz:gmv'],'dimension_ids':[],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','max_rows':10,'daily_runs':1}
    issued=client.post('/api/semantic/v1/query-tokens',json={'name':'获授权的分析Agent','days':1,'policy':policy})
    assert issued.status_code==200,issued.text
    headers={'Authorization':'Bearer '+issued.json()['token']}
    body={'metric_ids':['biz:gmv'],'dimension_ids':[],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    assert client.post(ROOT+'/preview',headers=headers,json=body|{'metric_ids':['biz:refund']}).status_code==403
    p=client.post(ROOT+'/preview',headers=headers,json=body)
    assert p.status_code==200,p.text
    q=client.post(ROOT+'/runs',headers=headers,json=body|{'expected_plan_hash':p.json()['plan_hash'],'idempotency_key':'token-query-0001'})
    assert q.status_code==403,q.text
    assert client.post(ROOT+'/approvals',headers=headers,json=body|{'plan_hash':p.json()['plan_hash'],
        'conversation_id':'token-cannot-approve-001','integration_token_id':issued.json()['id']}).status_code==403
    assert client.warehouse.calls==0
    # Valid admin cookie in this client must not widen Bearer permission.
    assert client.post('/api/semantic/v1/releases',headers=headers,json={'reason':'令牌不能管理版本'}).status_code==403
    second=client.post('/api/semantic/v1/query-tokens',json={'name':'同用户另一客户端','days':1,'policy':policy}).json()
    assert client.get(ROOT+'/runs/mq_00000000000000000000000000000000',headers={'Authorization':'Bearer '+second['token']}).status_code==404
    assert client.delete('/api/semantic/v1/access-tokens/'+issued.json()['id']).status_code==200
    assert client.post(ROOT+'/preview',headers=headers,json=body).status_code==401


def test_scoped_mcp_client_can_preview_but_cannot_execute_without_human_approval(client):
    release=setup_metrics(client)
    policy={'release_id':release['id'],'metric_ids':['biz:gmv'],'dimension_ids':[],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','max_rows':10,'daily_runs':1}
    issued=client.post('/api/semantic/v1/query-tokens',json={'name':'MCP指标客户端','days':1,'policy':policy}).json()
    assert 'metrics:preview' in issued['scopes']
    with client.app.state.store.transaction() as db:
        db.execute("UPDATE kp_semantic_tokens SET scopes='[\"semantic:read\",\"metrics:query\"]' WHERE id=?",(issued['id'],))
    issued['scopes']=['semantic:read','metrics:query']
    headers={'Authorization':'Bearer '+issued['token'],'Accept':'application/json, text/event-stream'}
    def rpc(name,args):
        method='tools/list' if name=='tools/list' else 'tools/call'
        params={} if name=='tools/list' else {'name':name,'arguments':args}
        r=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':method,'params':params})
        assert r.status_code==200,r.text
        return r.json()
    import json
    body={'metric_ids':['biz:gmv'],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    listed=rpc('tools/list',{})['result']['tools']
    assert 'preview_metrics' in {tool['name'] for tool in listed}
    assert 'metric_receipt' in {tool['name'] for tool in listed}
    assert 'query_metrics' not in {tool['name'] for tool in listed}
    preview=rpc('preview_metrics',body)['result']
    assert not preview['isError'],preview
    plan=json.loads(preview['content'][0]['text'])
    args=body|{'expected_plan_hash':plan['plan_hash'],'idempotency_key':'mcp-metrics-001'}
    denied=rpc('query_metrics',args)
    assert denied['error']['code']==-32601,denied
    assert client.post(ROOT+'/runs',headers=headers,json=args).status_code==403
    assert client.warehouse.calls==0


def test_preexisting_integration_queue_item_is_blocked_at_worker_boundary(client):
    import json,time
    release=setup_metrics(client)
    policy={'release_id':release['id'],'metric_ids':['biz:gmv'],'dimension_ids':[],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','max_rows':10,'daily_runs':1}
    issued=client.post('/api/semantic/v1/query-tokens',json={'name':'旧版排队任务','days':1,'policy':policy}).json()
    token_actor=client.app.state.semantic_access.authenticate(issued['token'])
    body={'metric_ids':['biz:gmv'],'dimension_ids':[],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    service=client.app.state.metric_queries
    plan=service.preview(MetricRequest(**body),token_actor)
    credential={k:token_actor[k] for k in ['id','credential_kind','token_id','scopes','policy'] if k in token_actor}
    run_id='mq_11111111111111111111111111111111'
    with service.store.transaction() as db:
        db.execute('''INSERT INTO kp_metric_runs(id,actor_id,credential,plan,plan_hash,state,created,idempotency_key)
            VALUES (?,?,?,?,?,'queued',?,?)''',
            (run_id,token_actor['id'],json.dumps(credential),json.dumps(plan),plan['plan_hash'],time.time(),'legacy-integration-queue-001'))
    assert service.step(run_id)
    response=client.get(ROOT+'/runs/'+run_id,headers={'Authorization':'Bearer '+issued['token']})
    assert response.status_code==200,response.text
    assert response.json()['state']=='failed'
    assert response.json()['result'] is None
    assert client.warehouse.calls==0


def test_human_approval_binds_user_conversation_plan_and_is_one_time(client):
    release=setup_metrics(client)
    policy={'release_id':release['id'],'metric_ids':['biz:gmv'],'dimension_ids':[],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','max_rows':10,'daily_runs':2}
    issued=client.post('/api/semantic/v1/query-tokens',json={'name':'批准桥测试','days':1,'policy':policy}).json()
    integration={'Authorization':'Bearer '+issued['token']}
    body={'metric_ids':['biz:gmv'],'dimension_ids':[],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    plan=client.post(ROOT+'/preview',headers=integration,json=body).json()
    wrong_hash=client.post(ROOT+'/approvals',json=body|{'plan_hash':'0'*64,'conversation_id':'librechat-conversation-001','integration_token_id':issued['id']})
    assert wrong_hash.status_code==409
    approval=client.post(ROOT+'/approvals',json=body|{'plan_hash':plan['plan_hash'],'conversation_id':'librechat-conversation-001','integration_token_id':issued['id']})
    assert approval.status_code==200,approval.text
    approval_token=approval.json()['approval_token']
    args=body|{'expected_plan_hash':plan['plan_hash'],'idempotency_key':'approved-query-001',
        'approval_token':approval_token,'conversation_id':'librechat-conversation-001'}
    wrong_conversation=client.post(ROOT+'/runs',headers=integration,json=args|{'conversation_id':'different-conversation'})
    assert wrong_conversation.status_code==403
    queued=client.post(ROOT+'/runs',headers=integration,json=args)
    assert queued.status_code==200,queued.text
    client.app.state.metric_queries.step()
    receipt=client.get(ROOT+'/runs/'+queued.json()['id'],headers=integration).json()
    assert receipt['state']=='succeeded',receipt
    assert receipt['approval']['conversation_id']=='librechat-conversation-001'
    assert receipt['approval']['plan_hash']==plan['plan_hash']
    replay=client.post(ROOT+'/runs',headers=integration,json=args)
    assert replay.status_code==200 and replay.json()['id']==queued.json()['id']
    second=client.post(ROOT+'/runs',headers=integration,json=args|{'idempotency_key':'approved-query-002'})
    assert second.status_code==403 and '批准' in second.text
    fresh=client.post(ROOT+'/approvals',json=body|{'plan_hash':plan['plan_hash'],
        'conversation_id':'librechat-conversation-expired','integration_token_id':issued['id']}).json()
    with client.app.state.store.transaction() as db:
        db.execute('UPDATE kp_metric_approvals SET expires=0 WHERE token_hash=?',
            (hashlib.sha256(fresh['approval_token'].encode()).hexdigest(),))
    expired=client.post(ROOT+'/runs',headers=integration,json=args|{'idempotency_key':'approved-query-expired',
        'approval_token':fresh['approval_token'],'conversation_id':'librechat-conversation-expired'})
    assert expired.status_code==403 and '批准' in expired.text
    assert client.warehouse.calls==2


def test_integration_token_can_execute_only_with_cookie_issued_bound_approval(client):
    release=setup_metrics(client)
    policy={'release_id':release['id'],'metric_ids':['biz:gmv'],'dimension_ids':[],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','max_rows':10,'daily_runs':2}
    issued=client.post('/api/semantic/v1/query-tokens',json={'name':'集成批准桥测试','days':1,'policy':policy}).json()
    headers={'Authorization':'Bearer '+issued['token']}
    body={'metric_ids':['biz:gmv'],'dimension_ids':[],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    plan=client.post(ROOT+'/preview',headers=headers,json=body).json()
    args=body|{'expected_plan_hash':plan['plan_hash'],'idempotency_key':'integration-approved-001'}
    denied=client.post(ROOT+'/runs',headers=headers,json=args)
    assert denied.status_code==403
    approval=client.post(ROOT+'/approvals',json=body|{'plan_hash':plan['plan_hash'],
        'conversation_id':'integration-conversation-001','integration_token_id':issued['id']})
    assert approval.status_code==200,approval.text
    executed=client.post(ROOT+'/runs',headers=headers,json=args|{'approval_token':approval.json()['approval_token'],
        'conversation_id':'integration-conversation-001'})
    assert executed.status_code==200,executed.text
    client.app.state.metric_queries.step()
    assert client.get(ROOT+'/runs/'+executed.json()['id'],headers=headers).json()['state']=='succeeded'
    assert client.warehouse.calls==2


def test_fact_identity_repeated_across_category_or_date_blocks_the_entire_result(client):
    setup_metrics(client)
    client.warehouse.extra_orders=[('a','t1','c2','10.10','2026-11-11 12:00:00','2026-11-11')]
    body={'metric_ids':['biz:gmv'],'dimension_ids':['biz:category'],'start':'2026-11-10','end':'2026-11-11','partition':'2026-11-11'}
    result=query(client,body)
    assert result['state']=='failed' and result['result'] is None,result
    assert '身份' in result['error']


def test_restarted_service_rejects_old_worker_late_completion(client):
    import threading
    setup_metrics(client)
    body={'metric_ids':['biz:gmv'],'dimension_ids':[],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    p=client.post(ROOT+'/preview',json=body).json()
    conversation_id='restart-query-conversation'
    approval=client.post(ROOT+'/approvals',json=body|{'plan_hash':p['plan_hash'],'conversation_id':conversation_id}).json()
    run=client.post(ROOT+'/runs',json=body|{'expected_plan_hash':p['plan_hash'],'idempotency_key':'restart-query-001',
        'approval_token':approval['approval_token'],'conversation_id':conversation_id}).json()
    entered=threading.Event();release=threading.Event();cancel=[]
    def block(cancelled):
        entered.set();assert release.wait(15);cancel.append(cancelled())
    client.warehouse.before_execute=block
    thread=threading.Thread(target=client.app.state.metric_queries.step);thread.start()
    assert entered.wait(10)
    home=client.app.state.store.home
    try:
        with TestClient(create_app(home,run_workers=False,warehouse=client.warehouse),headers={'Origin':'http://testserver'}) as restarted:
            restarted.post('/api/login',json={'username':'metric-admin','password':'metrics-test-password'})
            assert restarted.get(ROOT+'/runs/'+run['id']).json()['state']=='outcome_unknown'
            release.set();thread.join(15)
            assert not thread.is_alive()
            assert restarted.get(ROOT+'/runs/'+run['id']).json()['state']=='outcome_unknown'
            assert all(cancel)
    finally:release.set();thread.join(15)


def test_distinct_counts_are_not_summed_across_dimensions_and_are_labeled_nonadditive(client):
    approved(client,'biz:category','dimension',{'description':'来源类目','identity':['category'],'field':'category','data_type':'string'})
    approved(client,'biz:tenants','metric',{'description':'去重租户数','unit':'个','grain':['tenant','id'],
        'time':'event_time','null_policy':'preserve','query':{'table':'dwd_ec.orders','aggregation':'count_distinct',
        'identity':['tenant'],'event_time':'event_time','partition':'dt','unit':'个','unique_by':['tenant','id'],
        'filters':[],'dimensions':{'biz:category':{'field':'category','identity':'category'}}}},['biz:category'])
    activated(client)
    client.warehouse.extra_orders=[('c','t1','c2','0.00','2026-11-10 12:00:00','2026-11-11')]
    body={'metric_ids':['biz:tenants'],'dimension_ids':['biz:category'],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    grouped=query(client,body,'distinct-category-001')['result']
    assert sorted(r['metrics']['biz:tenants'] for r in grouped['rows'])==[1,2]
    total=query(client,body|{'dimension_ids':[]},'distinct-total-001')['result']
    assert total['rows'][0]['metrics']['biz:tenants']==2
    assert grouped['metric_semantics']['biz:tenants']['additivity']=='non_additive_over_groups'


def test_two_independent_http_clients_share_scoped_rest_and_mcp_preview(client):
    import asyncio,httpx,json
    release=setup_metrics(client)
    policy={'release_id':release['id'],'metric_ids':['biz:gmv'],'dimension_ids':[],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','max_rows':10,'daily_runs':2}
    issued=client.post('/api/semantic/v1/query-tokens',json={'name':'双客户端协议矩阵','days':1,'policy':policy}).json()
    headers={'Authorization':'Bearer '+issued['token'],'Accept':'application/json, text/event-stream'}
    body={'metric_ids':['biz:gmv'],'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    plan=client.post(ROOT+'/preview',headers=headers,json=body).json()
    async def second_client(method,params):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),base_url='http://testserver') as second:
            r=await second.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':method,'params':params})
            assert r.status_code==200,r.text
            return r.json()
    initialized=asyncio.run(second_client('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'independent-httpx-client','version':'1'}}))['result']
    assert initialized['protocolVersion']=='2025-03-26'
    args=body|{'expected_plan_hash':plan['plan_hash'],'idempotency_key':'two-clients-query-001'}
    preview=asyncio.run(second_client('tools/call',{'name':'preview_metrics','arguments':body}))['result']
    assert not preview['isError'],preview
    assert json.loads(preview['content'][0]['text'])['plan_hash']==plan['plan_hash']
    called=asyncio.run(second_client('tools/call',{'name':'query_metrics','arguments':args}))
    assert called['error']['code']==-32601,called
    assert client.post(ROOT+'/runs',headers=headers,json=args).status_code==403
    assert client.warehouse.calls==0
