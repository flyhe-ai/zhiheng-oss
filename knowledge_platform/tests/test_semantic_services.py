"""Public semantic-service acceptance: releases, evidence and consumers share one contract."""
import pytest
import json
import httpx
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.store import initialize
from kgsp.semantic_projection import SemanticProjector


class ReadOnlyWarehouse:
    def execute(self,sql,cancelled):
        import duckdb
        assert not cancelled()
        with duckdb.connect() as db:
            db.execute('CREATE SCHEMA dws_ec')
            db.execute('CREATE TABLE dws_ec.dws_trade_order_detail(order_time TIMESTAMP,order_amt DECIMAL(18,2),order_create_type INT,data_dt VARCHAR)')
            db.execute("INSERT INTO dws_ec.dws_trade_order_detail VALUES ('2026-11-10 09:00:00',10.10,0,'2026-11-11'),('2026-11-10 12:00:00',20.20,1,'2026-11-11'),('2026-11-10 12:00:00',999,10,'2026-11-11')")
            result=db.execute(sql)
            return [dict(zip([c[0] for c in result.description],row)) for row in result.fetchall()]


@pytest.fixture
def remote():
    state={'projects':[],'vertices':{},'edges':[],'writes':0,'down':False,'drift':False,'by_project':{}}
    def serve(request):
        path=request.url.path.rsplit('/',1)[-1]
        body=json.loads(request.content) if request.content else None
        if path=='project':
            if body:
                p=body|{'id':6+len(state['projects'])};state['projects'].append(p);return httpx.Response(200,json=p)
            return httpx.Response(200,json=state['projects'])
        if state['down']:raise httpx.ConnectError('synthetic outage',request=request)
        scoped=state['by_project'].setdefault(body.get('projectId') if isinstance(body,dict) else None,{'vertices':{},'edges':[]})
        if path=='queryProjectSchema':return httpx.Response(200,json={'spgTypes':[]})
        if path=='upsertVertex':
            state['writes']+=1
            for v in body['vertices']:scoped['vertices'][v['id']]=v['properties']
        if path=='upsertEdge':scoped['edges']=list({(e['srcId'],e['dstId']) for e in [*body['edges'],*[{'srcId':a,'dstId':b} for a,b in scoped['edges']]]})
        if path=='run':
            if '->' in body['dsl']:rows=[list(e) for e in scoped['edges']]
            else:
                fields=body['dsl'].split(' RETURN ')[1].split(',')
                rows=[[p[f.split('.')[1]] for f in fields] for p in scoped['vertices'].values()]
                if state['drift'] and rows:rows[0][1]='漂移名称'
            return httpx.Response(200,json={'task':{'status':'FINISH','resultTableResult':{'rows':rows}}})
        return httpx.Response(200,json={'success':True})
    return state,httpx.MockTransport(serve)


@pytest.fixture
def client(tmp_path,remote):
    store=initialize(tmp_path/'workspace')
    projector=SemanticProjector(store,transport=remote[1])
    with TestClient(create_app(tmp_path/'workspace',run_workers=False,semantic_projector=projector,warehouse=ReadOnlyWarehouse()),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'reviewer','password':'semantic-test-password'})
        yield c


def test_release_is_immutable_evidenced_and_not_active_before_review(client):
    path='/api/semantic/v1'
    assert client.get(path+'/status').json()['active_release'] is None
    created=client.post(path+'/releases',json={'reason':'首次电商语义发布，保留参考成熟度'})
    assert created.status_code==200,created.text
    release=created.json()
    assert release['state']=='draft' and release['published'] is False
    assert release['content_hash'] and release['record_count']>100
    detail=client.get(path+'/releases/'+release['id']).json()
    gmv=next(r for r in detail['records'] if r['id']=='ec_gmv')
    assert gmv['maturity']=='confirmed' and gmv['evidence']
    assert gmv['query_contract']['measure']=='order_amt'
    assert gmv['query_contract']['dimensions']['category_l1']['field']=='first_category_id'
    assert any(r['maturity']=='reference' for r in detail['records'])
    duplicate=client.post(path+'/releases',json={'reason':'重复准备相同内容'}).json()
    assert duplicate['id']==release['id']
    assert client.post(path+'/retrieve',json={'question':'GMV如何计算'}).status_code==409


def test_release_review_binds_digest_and_only_reviewer_session_can_approve(client):
    root='/api/semantic/v1/releases'
    release=client.post(root,json={'reason':'审核必须绑定确定摘要'}).json()
    key=release['id'];body={'expected_hash':release['content_hash'],'reason':'核对已有GMV口径，其他声明保持参考'}
    assert client.post(root+'/'+key+'/approve',json=body|{'expected_hash':'0'*64}).status_code==409
    reviewed=client.post(root+'/'+key+'/approve',json=body)
    assert reviewed.status_code==200,reviewed.text
    assert reviewed.json()['state']=='approved' and reviewed.json()['published'] is False
    assert client.get('/api/semantic/v1/status').json()['active_release'] is None


def test_projection_must_roundtrip_before_atomic_activation_and_rollback_checks_generation(client,remote):
    root='/api/semantic/v1/releases'
    release=client.post(root,json={'reason':'投影完整回读后才切换版本'}).json()
    key=release['id'];body={'expected_hash':release['content_hash'],'reason':'核对证据与成熟度'}
    assert client.post(root+'/'+key+'/project',json=body).status_code==409
    client.post(root+'/'+key+'/approve',json=body)
    projected=client.post(root+'/'+key+'/project',json=body)
    assert projected.status_code==200,projected.text
    assert projected.json()['projection']['verified'] is True
    assert client.get('/api/semantic/v1/status').json()['active_release'] is None
    active=client.post(root+'/'+key+'/activate',json=body|{'expected_generation':0})
    assert active.status_code==200,active.text
    assert active.json()['active_release']==key and active.json()['generation']==1
    assert client.post(root+'/'+key+'/activate',json=body|{'expected_generation':0}).status_code==409
    remote[0]['drift']=True
    assert client.post(root+'/'+key+'/activate',json=body|{'expected_generation':1}).status_code==409
    assert client.get('/api/semantic/v1/status').json()['generation']==1


def activated(client):
    root='/api/semantic/v1/releases'
    r=client.post(root,json={'reason':'黄金问题集的统一语义版本'}).json()
    body={'expected_hash':r['content_hash'],'reason':'核对既有口径及参考成熟度'}
    assert client.post(root+'/'+r['id']+'/approve',json=body).status_code==200
    p=client.post(root+'/'+r['id']+'/project',json=body)
    assert p.status_code==200 and p.json()['state']=='projected',p.text
    a=client.post(root+'/'+r['id']+'/activate',json=body|{'expected_generation':0})
    assert a.status_code==200,a.text
    return r


def test_retrieval_reuses_one_release_and_returns_metric_evidence_and_relationships(client):
    r=activated(client)
    root='/api/semantic/v1'
    for question,target in [('GMV怎么计算','ec_gmv'),('成交额的口径','ec_gmv'),('实际退款的成功时间','ec_refund_amount')]:
        result=client.post(root+'/retrieve',json={'question':question})
        assert result.status_code==200,result.text
        value=result.json()
        assert value['release_id']==r['id'] and value['algorithm']=='lexical_alias_relation_v1'
        assert target in {x['id'] for x in value['items']}
        assert value['items'][0]['evidence']
    unknown=client.post(root+'/retrieve',json={'question':'量子卫星发动机温度'}).json()
    assert unknown['items']==[] and unknown['status']=='not_found'


def test_grounded_answers_keep_refund_unknown_and_never_fabricate_data_values(client):
    r=activated(client);root='/api/semantic/v1'
    answer=client.post(root+'/ask',json={'question':'GMV怎么计算'}).json()
    assert answer['status']=='answered' and answer['release_id']==r['id']
    assert 'dws_ec.dws_trade_order_detail.order_amt' in answer['answer']
    assert any(c['locator']=='dws_ec.dws_trade_order_detail.order_amt' for c in answer['citations'])
    assert 'order_amt' in answer['answer'] and answer['citations']
    assert all(f['citation_ids'] for f in answer['facts'])
    assert not any('广告' in f['text'] for f in answer['facts'])
    refund=client.post(root+'/ask',json={'question':'实际退款成功时间是哪一个字段'}).json()
    assert refund['status']=='needs_evidence'
    assert '申请时间' in refund['answer']
    data=client.post(root+'/ask',json={'question':'昨天GMV是多少'}).json()
    assert data['status']=='needs_query' and data['query_executed'] is False
    suggestion=client.post('/api/semantic/v1/ask',json={'question':'查一下 GMV'}).json()
    assert suggestion['status']=='needs_query' and suggestion['query_suggestion']['status']=='needs_clarification'
    assert {'start','end','partition'}<=set(suggestion['query_suggestion']['missing'])
    assert suggestion['query_executed'] is False
    assert '99999999.99' not in data['answer']
    unknown=client.post(root+'/ask',json={'question':'量子卫星发动机温度'}).json()
    assert unknown['status']=='not_found' and unknown['citations']==[]


def test_followup_dates_complete_an_evidenced_query_without_losing_metric_context(client):
    activated(client);root='/api/semantic/v1'
    first=client.post(root+'/ask',json={'question':'按一级类目查询GMV是多少'}).json()
    assert first['query_suggestion']['status']=='needs_clarification'
    assert {'start','end','partition'}<=set(first['query_suggestion']['missing'])
    second=client.post(root+'/ask',json={'question':'业务日2026-11-10，快照2026-11-11','previous_id':first['id']}).json()
    assert second['conversation_id']==first['conversation_id']
    assert second['query_suggestion']['status']=='ready'
    assert second['query_suggestion']['request']=={'metric_ids':['ec_gmv'],'dimension_ids':['category_l1'],
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','release_id':second['release_id']}
    assert second['query_executed'] is False and second['citations']


def test_published_query_returns_actual_engine_result_with_release_binding(client):
    release=activated(client);root='/api/semantic/v1'
    body={'metric_id':'ec_gmv','start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11','release_id':release['id']}
    plan=client.post(root+'/query/preview',json=body).json()
    assert plan['semantic_binding']['release_id']==release['id']
    assert client.post(root+'/query',json=body|{'expected_plan_hash':'0'*64}).status_code==409
    queued=client.post(root+'/query',json=body|{'expected_plan_hash':plan['plan_hash']})
    assert queued.status_code==200,queued.text
    client.app.state.ecommerce_worker.step()
    run=client.get(root+'/runs/'+queued.json()['id']).json()
    assert run['state']=='succeeded' and run['result']['rows'][0]['value']=='30.30'
    assert run['plan']['semantic_binding']['release_id']==release['id']
    blocked=client.post(root+'/query/preview',json=body|{'metric_id':'ec_valid_order_cnt'}).json()
    assert blocked['can_trial'] is False and blocked['sql'] is None


def test_readonly_token_cannot_borrow_admin_cookie_and_revocation_is_immediate(client):
    root='/api/semantic/v1'
    issued=client.post(root+'/access-tokens',json={'name':'测试只读客户端','days':1})
    assert issued.status_code==200,issued.text
    token=issued.json()['token'];headers={'Authorization':'Bearer '+token}
    assert client.get(root+'/status',headers=headers).status_code==200
    assert token not in client.get(root+'/access-tokens').text
    assert client.get('/api/ecommerce/catalog',headers=headers).status_code==403
    assert client.post(root+'/releases',json={'reason':'不允许令牌修改发布'},headers=headers).status_code==403
    assert client.get(root+'/status',headers={'Authorization':'Bearer invalid-token'}).status_code==401
    assert client.delete(root+'/access-tokens/'+issued.json()['id']).status_code==200
    assert client.get(root+'/status',headers=headers).status_code==401


def test_mcp_json_transport_exposes_only_same_readonly_semantic_tools(client):
    token=client.post('/api/semantic/v1/access-tokens',json={'name':'MCP验收','days':1}).json()['token']
    headers={'Authorization':'Bearer '+token,'Accept':'application/json, text/event-stream'}
    init=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','clientInfo':{'name':'test','version':'1'},'capabilities':{}}})
    assert init.status_code==200,init.text
    assert init.json()['result']['protocolVersion']=='2025-03-26'
    notification=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','method':'notifications/initialized'})
    assert notification.status_code==202
    listed=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':2,'method':'tools/list'}).json()
    assert {t['name'] for t in listed['result']['tools']}=={'semantic_status','retrieve','ask','get_release'}
    called=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'semantic_status','arguments':{}}}).json()
    assert json.loads(called['result']['content'][0]['text'])==client.get('/api/semantic/v1/status',headers=headers).json()
    denied=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'publish','arguments':{}}})
    assert denied.json()['error']['code']==-32601
    assert client.get('/mcp',headers=headers).status_code==405
    assert client.post('/mcp',headers=headers,json=[]).status_code==400
    assert client.post('/mcp',headers=headers|{'Origin':'https://other.example'},json={'jsonrpc':'2.0','id':5,'method':'tools/list'}).status_code==403


def test_requirement_uses_shared_context_and_missing_tables_produce_unexecuted_task_package(client):
    release=activated(client);root='/api/semantic/v1'
    reuse=client.post(root+'/requirements',json={'question':'开发电商GMV日汇总，不扣退款，不额外限定已支付'}).json()
    assert reuse['status']=='reuse' and reuse['release_id']==release['id']
    assert 'ec_gmv' in {r['id'] for r in reuse['context']['items']}
    missing=client.post(root+'/requirements',json={'question':'新增用户复购率日报，底层表没有，来源需要采集'}).json()
    assert missing['status']=='development_required'
    assert missing['physical_existence']=='unknown' and missing['sql'] is None and missing['executed'] is False
    assert {a['layer'] for a in missing['proposed_assets']}=={'SOURCE','ODS','DIM','DWD','DWS'}
    assert missing['missing_contracts'] and missing['acceptance_cases']
    refund=client.post(root+'/requirements',json={'question':'开发成功退款金额日汇总'}).json()
    assert refund['status']=='needs_evidence'
    assert client.get(root+'/requirements/'+missing['id']).json()['release_id']==release['id']

def test_pilot_get_release_refuses_noncurrent_id_without_returning_records(client,monkeypatch):
    token=client.post('/api/semantic/v1/access-tokens',json={'name':'pilot','days':1}).json()
    monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_TOKEN_ID',token['id'])
    monkeypatch.setenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT','1')
    headers={'Authorization':'Bearer '+token['token']}; app=client.app
    called=[]
    def detail(*args):called.append(1);return {'records':['never return draft']}
    monkeypatch.setattr(app.state.semantic,'detail',detail)
    r=client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':14,'method':'tools/call','params':{'name':'get_release','arguments':{'release_id':'sem_not_current'}}}).json()['result']
    assert r['isError'] and 'never return draft' not in str(r) and not called


def test_refund_chat_names_missing_success_time_and_keeps_daily_query_blocked(client):
    activated(client)
    first=client.post('/api/chat/business-answer',json={
        'question':'退款金额是多少？','conversation_id':'refund-chat-0001','request_id':'refund-turn-0001'}).json()
    assert first['status']=='needs_evidence'
    assessment=first['refund_assessment']
    assert assessment['status']=='missing_success_time'
    assert assessment['query_blocked'] is True and first['query_executed'] is False
    assert assessment['selected_source']['table']=='dwd_ec.dwd_trade_df_refund_flow_record'
    assert assessment['selected_source']['measure']=='refund_amt'
    assert 'refund_time' in assessment['selected_source']['known_time_field']
    assert assessment['selected_source']['success_time_status']=='unverified'
    assert any(source['id']=='ec_after_sales_refund_amt' and source['selected'] is False
               for source in assessment['sources'])
    trend=client.post('/api/chat/business-answer',json={
        'question':'昨天退款金额是多少？','previous_id':first['id'],
        'conversation_id':'refund-chat-0001','request_id':'refund-turn-0002'}).json()
    assert trend['status']=='needs_evidence' and trend['refund_assessment']['query_blocked'] is True
    assert trend['query_suggestion'] is None and trend['query_executed'] is False
    assert client.app.state.store.one('SELECT COUNT(*) AS count FROM kp_metric_runs')['count']==0


def test_refund_chat_explains_metabase_order_cohort_as_different_time_scope(client,tmp_path):
    import hashlib
    from kgsp.kb.service import encoded
    activated(client)
    store=client.app.state.store;governance=client.app.state.metric_governance
    source_id='refund-metabase-source'
    card={'kind':'card','external_id':9005,'name':'已完成退款金额',
        'dataset_query':{'type':'native','database':21,
            'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas_prod.ods_fdm_refunds WHERE created_at >= '2026-11-01' AND status='refunded'"}},
        'lineage':{'classification':'measure','formula':'SUM(amount)','tables':['ods_ec_saas_prod.ods_fdm_refunds']}}
    raw=encoded(card).encode();(tmp_path/'card-9005.json').write_bytes(raw)
    blob_path=client.app.state.ingestion.base/(hashlib.sha256(raw).hexdigest()+'.txt')
    blob_path.write_bytes(raw)
    card_hash=hashlib.sha256(raw).hexdigest()
    with store.transaction() as db:
        db.execute('INSERT INTO sources(id,name,kind,root,groups_json) VALUES (?,?,?,?,?)',
                   (source_id,'合成 Metabase','directory',str(tmp_path),encoded(['team'])))
        reviewer_id=store.one("SELECT id FROM users WHERE username='reviewer'")['id']
        db.execute('INSERT INTO kp_ingestion_configs VALUES (?,?,?,0,3600,0,?,?,\'\',\'\')',
                   (source_id,'metabase',encoded({'base_url':'https://metabase.example.invalid'}),0,reviewer_id))
        db.execute('INSERT INTO kp_ingestion_objects VALUES (?,?,?,?,?)',
                   ('card9005',source_id,'card-9005.json','rev9005','current'))
        db.execute('INSERT INTO kp_ingestion_object_versions VALUES (?,?,?,?,?,?,?)',
                   ('card9005','rev9005',card_hash,str(blob_path),'v1','current',1.0))
        governance._upsert({
            'id':'9005:measure:0','name':'已完成退款金额','definition':'Metabase 原卡片查询定义，业务口径待审核。',
            'origin':'metabase_card','metric_id':None,'source_id':source_id,'source_object_id':'card9005',
            'source_revision':'rev9005','evidence':[{'kind':'metabase_card_definition','source_id':source_id,
                'object_id':'card9005','revision_id':'rev9005','external_key':'card-9005.json','locator':'dataset_query',
                'sha256':card_hash,'quote':card['dataset_query']}],
            'usage':{'recent_usage':True},'lineage':{'classification':'measure','formula':'SUM(amount)',
                'card_name':'已完成退款金额','tables':['ods_ec_saas_prod.ods_fdm_refunds']}
        },db)
    value=client.post('/api/chat/business-answer',json={
        'question':'退款金额按什么时间？','conversation_id':'refund-chat-0002','request_id':'refund-turn-0003'}).json()
    assessment=value['refund_assessment']
    assert assessment['status']=='scope_mismatch',assessment['sources']
    metabase=next(source for source in assessment['sources'] if source['id']=='metabase:9005')
    assert metabase['time_anchor']=='created_at（订单创建时间）'
    assert metabase['tables']==['ods_ec_saas_prod.ods_fdm_refunds']
    assert metabase['evidence'][0]['sha256']==card_hash
    assert any('时间锚点和统计范围不同' in issue for issue in assessment['issues'])
    assert any(ref['external_key']=='card-9005.json' for ref in metabase['evidence'])
    assert value['query_executed'] is False



def test_refund_chat_does_not_compare_a_stale_metabase_card_revision(client,tmp_path):
    from kgsp.kb.service import encoded
    activated(client);store=client.app.state.store;governance=client.app.state.metric_governance
    source_id='refund-metabase-stale-source'
    with store.transaction() as db:
        db.execute('INSERT INTO sources(id,name,kind,root,groups_json) VALUES (?,?,?,?,?)',
                   (source_id,'过期合成 Metabase','directory',str(tmp_path),encoded(['team'])))
        db.execute('INSERT INTO kp_ingestion_objects VALUES (?,?,?,?,?)',
                   ('stale-card9005',source_id,'card-9005.json','rev-new','current'))
        governance._upsert({'id':'9005:measure:0','name':'已完成退款金额','definition':'test','origin':'metabase_card',
            'metric_id':None,'source_id':source_id,'source_object_id':'stale-card9005','source_revision':'rev-old',
            'evidence':[{'kind':'metabase_card_definition','source_id':source_id,'object_id':'stale-card9005',
                'revision_id':'rev-old','external_key':'card-9005.json','locator':'dataset_query','sha256':'b'*64,
                'quote':{'type':'native','database':21,'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas_prod.ods_fdm_refunds WHERE created_at >= '2026-11-01'"}}}],
            'usage':{'recent_usage':True},'lineage':{'classification':'measure','formula':'SUM(amount)',
                'card_name':'已完成退款金额','tables':['ods_ec_saas_prod.ods_fdm_refunds']}},db)
    value=client.post('/api/chat/business-answer',json={'question':'退款金额口径是什么？',
        'conversation_id':'refund-chat-stale','request_id':'refund-stale-request'}).json()
    metabase=next(x for x in value['refund_assessment']['sources'] if x['id']=='metabase:9005')
    assert metabase['state']=='unavailable' and '已过期' in metabase['reason']
    assert value['refund_assessment']['status']=='missing_success_time'


def test_refund_chat_does_not_trust_cached_metabase_sql_when_source_hash_differs(client,tmp_path):
    import hashlib
    from kgsp.kb.service import encoded
    activated(client);store=client.app.state.store;governance=client.app.state.metric_governance
    source_root=tmp_path/'current-metabase-snapshot';source_root.mkdir()
    card={'kind':'card','external_id':9005,'dataset_query':{'type':'native','database':21,
        'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas_prod.ods_fdm_refunds WHERE status='refunded'"}}}
    raw=encoded(card).encode();source_file=source_root/'card-9005.json';source_file.write_bytes(raw)
    actual_hash=hashlib.sha256(raw).hexdigest();source_id='refund-metabase-hash-mismatch'
    blob_path=client.app.state.ingestion.base/(actual_hash+'.txt');blob_path.write_bytes(raw)
    with store.transaction() as db:
        db.execute('INSERT INTO sources(id,name,kind,root,groups_json) VALUES (?,?,?,?,?)',
                   (source_id,'摘要不匹配的合成 Metabase','directory',str(source_root),encoded(['team'])))
        reviewer_id=store.one("SELECT id FROM users WHERE username='reviewer'")['id']
        db.execute('INSERT INTO kp_ingestion_configs VALUES (?,?,?,0,3600,0,?,?,\'\',\'\')',
                   (source_id,'metabase',encoded({'base_url':'https://metabase.example.invalid'}),0,reviewer_id))
        db.execute('INSERT INTO kp_ingestion_objects VALUES (?,?,?,?,?)',
                   ('hash-mismatch-card9005',source_id,'card-9005.json','rev-hash-mismatch','current'))
        db.execute('INSERT INTO kp_ingestion_object_versions VALUES (?,?,?,?,?,?,?)',
                   ('hash-mismatch-card9005','rev-hash-mismatch',actual_hash,str(blob_path),'v1','current',1.0))
        governance._upsert({'id':'9005:measure:hash-mismatch','name':'已完成退款金额','definition':'test',
            'origin':'metabase_card','metric_id':None,'source_id':source_id,
            'source_object_id':'hash-mismatch-card9005','source_revision':'rev-hash-mismatch',
            'evidence':[{'kind':'metabase_card_definition','source_id':source_id,'object_id':'hash-mismatch-card9005',
                'revision_id':'rev-hash-mismatch','external_key':'card-9005.json','locator':'dataset_query',
                'sha256':'a'*64,'quote':{'type':'native','database':21,
                    'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas_prod.ods_fdm_refunds WHERE created_at >= '2026-11-01'"}}}],
            'usage':{'recent_usage':True},'lineage':{'classification':'measure','formula':'SUM(amount)',
                'card_name':'已完成退款金额','tables':['ods_ec_saas_prod.ods_fdm_refunds']}},db)
    value=client.post('/api/chat/business-answer',json={'question':'退款金额按什么时间？',
        'conversation_id':'refund-chat-hash-mismatch','request_id':'refund-hash-mismatch-request'}).json()
    metabase=next(x for x in value['refund_assessment']['sources'] if x['id']=='metabase:9005')
    assert metabase['state']=='unavailable'
    assert actual_hash not in str(metabase['evidence'])
    assert value['refund_assessment']['status']=='missing_success_time'
    assert value['refund_assessment']['query_blocked'] is True
    assert value['query_executed'] is False


def test_refund_chat_rejects_cached_metabase_sql_that_differs_from_hashed_source(client,tmp_path):
    import hashlib
    from kgsp.kb.service import encoded
    activated(client);store=client.app.state.store;governance=client.app.state.metric_governance
    source_root=tmp_path/'cached-query-mismatch';source_root.mkdir()
    actual_query={'type':'native','database':21,
        'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas_prod.ods_fdm_refunds WHERE status='refunded'"}}
    card={'kind':'card','external_id':9005,'name':'已完成退款金额','dataset_query':actual_query,
        'lineage':{'classification':'measure','formula':'SUM(amount)','tables':['ods_ec_saas_prod.ods_fdm_refunds']}}
    raw=encoded(card).encode();source_file=source_root/'card-9005.json';source_file.write_bytes(raw)
    card_hash=hashlib.sha256(raw).hexdigest();source_id='refund-metabase-cached-query-mismatch'
    blob_path=client.app.state.ingestion.base/(card_hash+'.txt');blob_path.write_bytes(raw)
    cached_query={'type':'native','database':21,
        'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas_prod.ods_fdm_refunds WHERE created_at >= '2026-11-01'"}}
    with store.transaction() as db:
        db.execute('INSERT INTO sources(id,name,kind,root,groups_json) VALUES (?,?,?,?,?)',
                   (source_id,'缓存查询不一致的合成 Metabase','directory',str(source_root),encoded(['team'])))
        reviewer_id=store.one("SELECT id FROM users WHERE username='reviewer'")['id']
        db.execute('INSERT INTO kp_ingestion_configs VALUES (?,?,?,0,3600,0,?,?,\'\',\'\')',
                   (source_id,'metabase',encoded({'base_url':'https://metabase.example.invalid'}),0,reviewer_id))
        db.execute('INSERT INTO kp_ingestion_objects VALUES (?,?,?,?,?)',
                   ('cached-query-card9005',source_id,'card-9005.json','rev-cached-query','current'))
        db.execute('INSERT INTO kp_ingestion_object_versions VALUES (?,?,?,?,?,?,?)',
                   ('cached-query-card9005','rev-cached-query',card_hash,str(blob_path),'v1','current',1.0))
        governance._upsert({'id':'9005:measure:cached-query','name':'已完成退款金额','definition':'test',
            'origin':'metabase_card','metric_id':None,'source_id':source_id,
            'source_object_id':'cached-query-card9005','source_revision':'rev-cached-query',
            'evidence':[{'kind':'metabase_card_definition','source_id':source_id,'object_id':'cached-query-card9005',
                'revision_id':'rev-cached-query','external_key':'card-9005.json','locator':'dataset_query',
                'sha256':card_hash,'quote':cached_query}],
            'usage':{'recent_usage':True},'lineage':{'classification':'measure','formula':'SUM(amount)',
                'card_name':'已完成退款金额','tables':['ods_ec_saas_prod.ods_fdm_refunds']}},db)
    value=client.post('/api/chat/business-answer',json={'question':'退款金额按什么时间？',
        'conversation_id':'refund-chat-cached-query-mismatch','request_id':'refund-cached-query-mismatch-request'}).json()
    metabase=next(x for x in value['refund_assessment']['sources'] if x['id']=='metabase:9005')
    assert metabase['state']=='unavailable'
    assert value['refund_assessment']['status']=='missing_success_time'
    assert value['refund_assessment']['query_blocked'] is True
