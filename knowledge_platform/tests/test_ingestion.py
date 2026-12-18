"""Continuous ingestion acceptance at HTTP, file, clock and remote transport seams."""
from pathlib import Path
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.kb.service import Knowledge,Problem
from kgsp.kb.worker import execute
from kgsp.kb.connectors import snapshot
from kgsp.kb.parsers import parse
from kgsp.source_connectors import IntegrationCredentials

PREFIX='/api/ingestion'


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path/'home',run_workers=False),headers={'Origin':'http://testserver'}) as c:
        assert c.post('/api/setup',json={'username':'ingest-admin','password':'ingestion-test-password'}).status_code==200
        yield c


def scan(client,source,key):
    queued=client.post(PREFIX+'/sources/'+source+'/scan',json={'idempotency_key':key})
    assert queued.status_code==200,queued.text
    assert client.post(PREFIX+'/tick').status_code==200
    result=client.get(PREFIX+'/runs/'+queued.json()['id'])
    assert result.status_code==200,result.text
    return result.json()


def drain_documents(client,source):
    knowledge=Knowledge(client.app.state.store)
    while job:=knowledge.claim(source_id=source):execute(knowledge,job)


def test_metabase_mbql_resolves_numeric_tables_and_fields_without_query_execution(tmp_path):
    calls=[]
    def serve(request):
        calls.append((request.method,request.url.path))
        values={'/api/card/42':{'id':42,'name':'ODS订单数量','dataset_query':{'type':'query','database':3,
            'query':{'source-table':7,'breakout':[['field',9,None]],'aggregation':[['count']]}}},
            '/api/table/7':{'id':7,'schema':'ods_ec_saas','name':'orders','db_id':3},
            '/api/field/9':{'id':9,'table_id':7,'name':'tenant_id','base_type':'type/Text'}}
        return httpx.Response(200,json=values[request.url.path])
    from kgsp.source_connectors import collect
    items=collect('metabase',{'base_url':'https://metabase.example','card_ids':[42]},None,'synthetic-key',httpx.MockTransport(serve))
    card=json.loads(next(i.raw for i in items if i.key=='card-42.json'))
    assert card['lineage']['status']=='mbql_resolved'
    assert card['lineage']['tables']==['ods_ec_saas.orders']
    assert card['lineage']['fields']==[{'field_id':9,'table':'ods_ec_saas.orders','field':'tenant_id'}]
    assert card['lineage']['requires_dwd_dws_modeling'] is True
    assert all(method=='GET' and 'query' not in path for method,path in calls)


def test_metabase_modern_native_stage_is_not_misreported_as_empty_mbql():
    from kgsp.source_connectors import collect
    def serve(request):return httpx.Response(200,json={'id':269,'name':'GMV','dataset_query':{
        'database':2,'lib/type':'mbql/query','stages':[{'lib/type':'mbql.stage/native',
            'native':'SELECT SUM(order_amt) AS value FROM dws_ec.dws_trade_order_detail'}]}})
    items=collect('metabase',{'base_url':'https://metabase.example','card_ids':[269]},None,'synthetic-key',httpx.MockTransport(serve))
    value=json.loads(items[0].raw)
    assert value['lineage']['tables']==['dws_ec.dws_trade_order_detail']
    assert value['lineage']['status']=='static_parsed'
    assert value['normalized_query']['type']=='native' and value['normalized_query']['native']['query'].startswith('SELECT')
    assert value['dataset_query']['lib/type']=='mbql/query'


def test_metabase_template_lineage_marks_ods_and_preserves_catalog_without_executing():
    from kgsp.source_connectors import sql_lineage
    value=sql_lineage("SELECT SUM(amount) FROM ec_spark_catalog.ods_ec_saas_prod.ods_fdm_refunds WHERE 1=1 [[AND created_at >= CAST({{start_date}} AS DATE)]]")
    assert value['status']=='static_template_parsed'
    assert value['tables']==['ods_ec_saas_prod.ods_fdm_refunds']
    assert value['qualified_tables']==['ec_spark_catalog.ods_ec_saas_prod.ods_fdm_refunds']
    assert value['requires_dwd_dws_modeling'] is True and value['executed'] is False


def test_file_collection_retains_immutable_versions_and_independent_content_differences(client,tmp_path):
    folder=tmp_path/'input';folder.mkdir()
    document=folder/'gmv.md';document.write_text('GMV按订单商品行金额汇总，不扣退款。\n')
    source=client.post(PREFIX+'/sources',json={'name':'电商口径资料','provider':'directory',
        'config':{'root':str(folder)},'interval_seconds':300,'schedule_enabled':False})
    assert source.status_code==200,source.text
    key=source.json()['id']
    first=scan(client,key,'source-first-001')
    assert first['state']=='succeeded' and first['summary']=={'added':1,'changed':0,'missing':0,'unchanged':0}
    same=client.post(PREFIX+'/sources/'+key+'/scan',json={'idempotency_key':'source-first-001'}).json()
    assert same['id']==first['id']
    duplicate=scan(client,key,'source-repeat-002')
    assert duplicate['revision_id']==first['revision_id'] and duplicate['summary']['unchanged']==1
    document.write_text('GMV按订单商品行金额汇总，不扣退款。\n保留 order_create_type <> 10。\n')
    changed=scan(client,key,'source-change-003')
    assert changed['summary']=={'added':0,'changed':1,'missing':0,'unchanged':0}
    assert changed['revision_id']!=first['revision_id']
    obj=client.get(PREFIX+'/sources/'+key+'/objects').json()['items'][0]
    history=client.get(PREFIX+'/objects/'+obj['id']).json()
    assert len(history['versions'])==2 and 'order_create_type <> 10' in history['diff']
    assert history['versions'][1]['content']=='GMV按订单商品行金额汇总，不扣退款。\n'
    versions=client.get(PREFIX+'/sources/'+key+'/versions').json()['items']
    assert len(versions)==2


def test_missing_and_failed_source_never_delete_history_and_reappearance_is_idempotent(client,tmp_path):
    folder=tmp_path/'input';folder.mkdir();doc=folder/'order.md';doc.write_text('订单身份由租户与订单号组成。')
    source=client.post(PREFIX+'/sources',json={'name':'订单资料','provider':'directory','config':{'root':str(folder)}}).json()['id']
    first=scan(client,source,'presence-first-001')
    obj=client.get(PREFIX+'/sources/'+source+'/objects').json()['items'][0]['id']
    doc.unlink()
    missing=scan(client,source,'presence-missing-002')
    assert missing['summary']['missing']==1
    assert client.get(PREFIX+'/objects/'+obj).json()['deleted'] is False
    folder.rename(tmp_path/'offline-input')
    failed=scan(client,source,'presence-offline-003')
    assert failed['state']=='failed' and failed['summary'] is None
    assert client.get(PREFIX+'/objects/'+obj).json()['versions'][1]['content']=='订单身份由租户与订单号组成。'
    (tmp_path/'offline-input').rename(folder)
    doc.write_text('订单身份由租户与订单号组成。')
    recovered=scan(client,source,'presence-recovered-004')
    assert recovered['state']=='succeeded'
    again=scan(client,source,'presence-again-005')
    assert again['summary']=={'added':0,'changed':0,'missing':0,'unchanged':1}
    assert client.get(PREFIX+'/objects/'+obj).json()['versions'][0]['content']=='订单身份由租户与订单号组成。'


def test_source_policy_revokes_historical_objects_and_queue(client,tmp_path):
    folder=tmp_path/'input';folder.mkdir();(folder/'policy.md').write_text('仅电商团队可读。')
    source=client.post(PREFIX+'/sources',json={'name':'权限资料','provider':'directory','config':{'root':str(folder)}}).json()['id']
    run=scan(client,source,'policy-first-001')
    obj=client.get(PREFIX+'/sources/'+source+'/objects').json()['items'][0]['id']
    changed=client.patch(PREFIX+'/sources/'+source,json={'enabled':True,'groups':['other-team'],
        'schedule_enabled':False,'interval_seconds':300})
    assert changed.status_code==200,changed.text
    assert client.get(PREFIX+'/objects/'+obj).status_code==404
    assert client.get(PREFIX+'/runs/'+run['id']).status_code==404
    assert source not in {s['id'] for s in client.get(PREFIX+'/sources').json()['items']}


def test_persistent_timer_makes_one_catchup_run_without_overlap_or_duplicate_versions(tmp_path):
    now=[1000.0];folder=tmp_path/'input';folder.mkdir();(folder/'a.md').write_text('GMV口径。')
    home=tmp_path/'timed-home'
    with TestClient(create_app(home,run_workers=False,ingestion_clock=lambda:now[0]),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'timer-admin','password':'timer-test-password'})
        source=c.post(PREFIX+'/sources',json={'name':'定时资料','provider':'directory','config':{'root':str(folder)},
            'schedule_enabled':True,'interval_seconds':300}).json()['id']
        assert c.post(PREFIX+'/tick').json()['processed'] is True
        assert c.post(PREFIX+'/tick').json()['processed'] is False
        assert len(c.get(PREFIX+'/runs').json()['items'])==1
    now[0]=9000.0
    with TestClient(create_app(home,run_workers=False,ingestion_clock=lambda:now[0]),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/login',json={'username':'timer-admin','password':'timer-test-password'})
        assert c.post(PREFIX+'/tick').json()['processed'] is True
        assert c.post(PREFIX+'/tick').json()['processed'] is False
        assert len(c.get(PREFIX+'/runs').json()['items'])==2
        assert len(c.get(PREFIX+'/sources/'+source+'/versions').json()['items'])==1


def test_metabase_collects_definitions_and_ods_gap_without_running_cards_or_leaking_key(tmp_path):
    seen=[]
    class Secrets:
        def __init__(self):self.values={}
        def set(self,key,value):self.values[key]=value
        def get(self,key):return self.values.get(key)
    def serve(request):
        seen.append((request.method,request.url.path))
        assert request.headers['X-API-Key']=='synthetic-metabase-key'
        if request.url.path=='/api/card/269':
            return httpx.Response(200,json={'id':269,'name':'电商GMV','updated_at':'2026-11-18T00:00:00Z','database_id':2,
                'dataset_query':{'type':'native','database':2,'native':{'query':'SELECT SUM(order_amt) FROM dws_ec.dws_trade_order_detail'}}})
        if request.url.path=='/api/card/9005':
            return httpx.Response(200,json={'id':9005,'name':'退款','dataset_query':{'type':'native','database':2,
                'native':{'query':"SELECT SUM(amount) FROM ods_ec_saas.ods_fdm_refunds WHERE status='succeeded'"}}})
        return httpx.Response(404)
    home=tmp_path/'metabase-home'
    with TestClient(create_app(home,run_workers=False,ingestion_transport=httpx.MockTransport(serve),integration_credentials=Secrets()),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'mb-admin','password':'metabase-test-password'})
        created=c.post(PREFIX+'/sources',json={'name':'电商Metabase','provider':'metabase',
            'config':{'base_url':'https://metabase.example.test','card_ids':[269,9005]},'credential':'synthetic-metabase-key'})
        assert created.status_code==200,created.text
        assert 'synthetic-metabase-key' not in created.text
        run=scan(c,created.json()['id'],'metabase-scan-001')
        assert run['state']=='succeeded' and run['summary']['added']==2
        objects=c.get(PREFIX+'/sources/'+created.json()['id']+'/objects').json()['items']
        docs=[c.get(PREFIX+'/objects/'+o['id']).json()['versions'][0]['content'] for o in objects]
        refund=next(json.loads(d) for d in docs if json.loads(d)['external_id']==9005)
        assert refund['lineage']['requires_dwd_dws_modeling'] is True
        assert refund['lineage']['tables']==['ods_ec_saas.ods_fdm_refunds']
        assert seen==[('GET','/api/card/269'),('GET','/api/card/9005')]
        for p in home.rglob('*'):
            if p.is_file():assert b'synthetic-metabase-key' not in p.read_bytes()


def test_metabase_partial_failure_keeps_previous_snapshot_and_never_follows_redirect(tmp_path):
    state={'failed':False,'redirect':False,'requests':[]}
    class Secrets:
        def set(self,key,value):pass
        def get(self,key):return 'test-only-metabase-key'
    def serve(request):
        state['requests'].append(str(request.url))
        if state['redirect']:return httpx.Response(302,headers={'Location':'https://untrusted.example/steal'})
        if state['failed'] and request.url.path.endswith('/2'):return httpx.Response(403)
        key=int(request.url.path.split('/')[-1])
        return httpx.Response(200,json={'id':key,'name':'card'+str(key),'dataset_query':{'type':'native','native':{'query':'SELECT 1'}}})
    with TestClient(create_app(tmp_path/'partial-home',run_workers=False,ingestion_transport=httpx.MockTransport(serve),integration_credentials=Secrets()),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'mb-admin','password':'metabase-test-password'})
        source=c.post(PREFIX+'/sources',json={'name':'受控卡片','provider':'metabase',
            'config':{'base_url':'https://metabase.example.test','card_ids':[1,2]}}).json()['id']
        first=scan(c,source,'remote-first-001')
        state['failed']=True
        failed=scan(c,source,'remote-failed-002')
        assert failed['state']=='failed' and failed['revision_id'] is None and failed['summary'] is None
        assert len(c.get(PREFIX+'/sources/'+source+'/versions').json()['items'])==1
        assert all(o['availability']=='current' for o in c.get(PREFIX+'/sources/'+source+'/objects').json()['items'])
        state['redirect']=True
        assert scan(c,source,'remote-redirect-003')['state']=='failed'
        assert not any('untrusted.example' in url for url in state['requests'])


def test_source_revocation_during_remote_collection_rejects_late_commit(tmp_path):
    state={'revoke':None}
    class Secrets:
        def set(self,key,value):pass
        def get(self,key):return 'test-key'
    def serve(request):
        state['revoke']()
        return httpx.Response(200,json={'id':1,'name':'private-card','dataset_query':{}})
    with TestClient(create_app(tmp_path/'revoked-home',run_workers=False,ingestion_transport=httpx.MockTransport(serve),integration_credentials=Secrets()),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'mb-admin','password':'metabase-test-password'})
        source=c.post(PREFIX+'/sources',json={'name':'延迟结果','provider':'metabase',
            'config':{'base_url':'https://metabase.example.test','card_ids':[1]}}).json()['id']
        state['revoke']=lambda:c.patch(PREFIX+'/sources/'+source,json={'enabled':False,'groups':['team'],
            'schedule_enabled':False,'interval_seconds':300})
        result=scan(c,source,'late-snapshot-001')
        assert result['state']=='failed' and result['revision_id'] is None
        assert c.get(PREFIX+'/sources/'+source+'/versions').json()['items']==[]


def test_repeated_missing_runs_preserve_real_knowledge_object_and_history(client,tmp_path):
    folder=tmp_path/'input';folder.mkdir();doc=folder/'order.md';doc.write_text('订单按租户与订单号识别。')
    source=client.post(PREFIX+'/sources',json={'name':'持续缺失验证','provider':'directory','config':{'root':str(folder)}}).json()['id']
    scan(client,source,'kb-present-001');drain_documents(client,source)
    initial=client.get('/api/knowledge',params={'source_id':source}).json()['items'][0]
    doc.unlink()
    for key in ['kb-missing-002','kb-missing-003','kb-missing-004']:
        scan(client,source,key);drain_documents(client,source)
        actual=client.get('/api/knowledge/'+initial['id']).json()
        assert actual['deleted'] is False
    doc.write_text('订单按租户与订单号识别。')
    scan(client,source,'kb-recovered-005');drain_documents(client,source)
    assert client.get('/api/knowledge/'+initial['id']).json()['deleted'] is False


def test_old_knowledge_lease_cannot_commit_after_source_snapshot_switch(client,tmp_path):
    folder=tmp_path/'input';folder.mkdir();doc=folder/'rule.md';doc.write_text('旧口径A')
    source=client.post(PREFIX+'/sources',json={'name':'快照切换验证','provider':'directory','config':{'root':str(folder)}}).json()['id']
    scan(client,source,'kb-lease-a-001')
    knowledge=Knowledge(client.app.state.store);old_job=knowledge.claim(source_id=source)
    assert old_job is not None
    items=snapshot(knowledge.source(source))
    prepared=[]
    for item in items:
        knowledge.store_blob(item);prepared.append((item,parse(item.key,item.raw),None))
    doc.write_text('新口径B')
    scan(client,source,'kb-lease-b-002')
    with pytest.raises(Problem):knowledge.apply_snapshot(old_job,prepared)
    drain_documents(client,source)
    obj=client.get('/api/knowledge',params={'source_id':source}).json()['items'][0]
    content=client.get('/api/knowledge/'+obj['id']+'/versions/'+obj['latest_revision']).json()
    assert '新口径B' in json.dumps(content,ensure_ascii=False)
    assert '旧口径A' not in json.dumps(content,ensure_ascii=False)


def test_credential_recovery_replaces_old_memory_fallback_without_serializing_secrets(tmp_path):
    class Backend:
        failed=True
        def __init__(self):self.values={}
        def set_password(self,service,key,value):
            if self.failed:raise RuntimeError('synthetic keychain unavailable')
            self.values[(service,key)]=value
        def get_password(self,service,key):return self.values.get((service,key))
    backend=Backend();secrets=IntegrationCredentials(tmp_path,backend=backend)
    secrets.set('source','old-ephemeral-key')
    assert secrets.get('source')=='old-ephemeral-key'
    backend.failed=False;secrets.set('source','new-secure-key')
    assert secrets.get('source')=='new-secure-key'
    assert IntegrationCredentials(tmp_path,backend=backend).get('source')=='new-secure-key'


def test_rotated_credential_invalidates_inflight_metabase_snapshot(tmp_path):
    state={'rotate':None}
    class Secrets:
        def __init__(self):self.values={}
        def set(self,key,value):self.values[key]=value
        def get(self,key):return self.values.get(key)
    def serve(request):
        assert request.headers['X-API-Key']=='old-source-key'
        state['rotate']()
        return httpx.Response(200,json={'id':1,'name':'old-scope-card','dataset_query':{}})
    with TestClient(create_app(tmp_path/'rotation-home',run_workers=False,ingestion_transport=httpx.MockTransport(serve),integration_credentials=Secrets()),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'mb-admin','password':'metabase-test-password'})
        source=c.post(PREFIX+'/sources',json={'name':'凭据轮换验证','provider':'metabase',
            'config':{'base_url':'https://metabase.example.test','card_ids':[1]},'credential':'old-source-key'}).json()['id']
        state['rotate']=lambda:c.post(PREFIX+'/sources/'+source+'/credential',json={'credential':'new-source-key'})
        assert scan(c,source,'rotating-source-001')['state']=='failed'
        assert c.get(PREFIX+'/sources/'+source+'/versions').json()['items']==[]
