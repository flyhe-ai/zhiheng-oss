"""Data development acceptance at the HTTP and model-provider boundaries."""
import pytest
import json
import threading
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from fastapi.testclient import TestClient
from kgsp.app import create_app


class MemoryKeyring:
    def __init__(self):self.values={}
    def get_password(self,service,account):return self.values.get((service,account))
    def set_password(self,service,account,password):self.values[(service,account)]=password
    def delete_password(self,service,account):self.values.pop((service,account),None)


@pytest.fixture
def client(tmp_path,keyring):
    with TestClient(create_app(tmp_path/'workspace', run_workers=False, model_keyring=keyring),
                    headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'developer','password':'development-test-password'})
        yield c


@pytest.fixture
def keyring():return MemoryKeyring()


def test_model_configuration_survives_service_restart_without_persisting_key(client,tmp_path,keyring):
    secret='synthetic-key-for-http-test-only'
    response=client.post('/api/development/model',json={
        'base_url':'https://model.example.invalid/v1',
        'model':'demo-model','api_key':secret})
    assert response.status_code==200
    assert response.json()['configured'] is True
    assert secret not in response.text
    assert secret not in client.get('/api/development/model').text
    assert response.json()['credential_storage']=='secure_keychain'
    assert response.json()['restart_requires_key'] is False
    invalid=client.post('/api/development/model',json={'model':123,'api_key':secret})
    assert invalid.status_code==422 and secret not in invalid.text
    for path in (tmp_path/'workspace').rglob('*'):
        if path.is_file():assert secret.encode() not in path.read_bytes()
    with TestClient(create_app(tmp_path/'workspace',run_workers=False,model_keyring=keyring),
                    headers={'Origin':'http://testserver'}) as restarted:
        restarted.post('/api/login',json={'username':'developer','password':'development-test-password'})
        status=restarted.get('/api/development/model')
        assert status.status_code==200 and status.json()['configured'] is True
        assert status.json()['model']=='demo-model'
        assert secret not in status.text
        assert restarted.delete('/api/development/model').json()['configured'] is False
        assert keyring.values=={}
    client.post('/api/logout')
    assert client.get('/api/development/model').status_code==401


def test_requirement_creates_versioned_context_and_repeated_submit_is_idempotent(client):
    body={'requirement':'开发电商 GMV 日汇总，沿用已确认口径',
          'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11',
          'idempotency_key':'test-requirement-1'}
    response=client.post('/api/development/runs',json=body)
    assert response.status_code==200,response.text
    run=response.json()
    assert run['state']=='prepared' and run['published'] is False
    assert run['context']['metric']['id']=='ec_gmv'
    assert run['context']['evidence']
    assert all(e['id'] and e['sha256'] for e in run['context']['evidence'])
    assert run['context']['metadata']['document']['semantic_layer']=={}
    assert client.post('/api/development/runs',json=body).json()['id']==run['id']
    assert client.post('/api/development/runs',json=body|{'requirement':'改成净GMV'}).status_code==409
    assert client.post('/api/development/runs/'+run['id']+'/generate').status_code==409
    assert client.get('/api/development/runs/'+run['id']).json()['state']=='prepared'


def test_unrelated_metric_is_assessed_without_silently_selecting_gmv(client):
    response=client.post('/api/development/assess',json={'requirement':'开发电商每个用户最近一天的用户数'})
    assert response.status_code==200,response.text
    assessment=response.json()
    assert assessment['status']=='unsupported'
    assert assessment['selected_metric'] is None
    assert assessment['model_calls']==assessment['warehouse_queries']==0
    assert assessment['gaps'] and assessment['next_steps']


@pytest.mark.parametrize('text,tables,status,code',[
    ('开发 GMV 日汇总',['ec:dws_ec.new_sales_table'],'needs_discovery','unregistered_asset'),
    ('退款成功日期统计成功退款金额',[],'needs_evidence','refund_success_time_unverified'),
    ('开发净 GMV，扣除退款',[],'needs_confirmation','metric_definition_change'),
    ('按商品类目统计 GMV',[],'needs_evidence','dimension_mapping_unverified'),
    ('底层表还没有，开发 GMV 日汇总',[],'needs_discovery','source_availability_unknown'),
    ('开发 GMV 日汇总，来源 dws_ec.new_sales_table',[],'needs_discovery','unregistered_asset'),
])
def test_requirement_gaps_are_explicit_and_do_not_claim_physical_absence(client,text,tables,status,code):
    response=client.post('/api/development/assess',json={'requirement':text,'source_tables':tables})
    assert response.status_code==200,response.text
    value=response.json()
    assert value['status']==status
    assert code in {g['code'] for g in value['gaps']}
    assert value['warehouse_queries']==value['model_calls']==0
    if code=='unregistered_asset':
        assert value['gaps'][0]['physical_existence']=='unknown'


def test_new_user_count_requirement_is_persisted_as_blocked_without_model_or_gmv_context(client):
    body={'requirement':'开发最近一天的电商用户数','start':'2026-11-10','end':'2026-11-10',
          'partition':'2026-11-11','idempotency_key':'users-must-not-be-gmv'}
    response=client.post('/api/development/runs',json=body)
    assert response.status_code==200,response.text
    value=response.json()
    assert value['state']=='blocked'
    assert value['context']['metric'] is None and value['ontology'] is None and value['plan'] is None
    assert value['assessment']['status']=='unsupported'
    assert client.post('/api/development/runs/'+value['id']+'/generate').json()['state']=='blocked'
    assert client.post('/api/development/runs/'+value['id']+'/validate').status_code==409


def test_requirement_accepts_dwd_dws_ontology_scope_and_keeps_excluded_order_table_out(client):
    body={'requirement':'抽取电商 DWD/DWS 本体与指标候选',
          'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11',
          'idempotency_key':'dwd-dws-scope-1',
          'source_tables':['ec:dwd_ec.dwd_trade_df_order_sku_detail',
                           'ec:dws_ec.dws_trade_order_detail'],
          'excluded_tables':['ec:dwd_ec.dwd_trade_df_order_detail']}
    response=client.post('/api/development/runs',json=body)
    assert response.status_code==200,response.text
    run=response.json()
    tables=[t['id'] for db in run['context']['metadata']['document']['data_layer']['databases']
            for schema in db['schemas'] for t in schema['tables']]
    assert tables==['ec:dwd_ec.dwd_trade_df_order_sku_detail','ec:dws_ec.dws_trade_order_detail']
    assert 'ec:dwd_ec.dwd_trade_df_order_detail' not in tables
    assert run['context']['selection']['excluded_tables']==['ec:dwd_ec.dwd_trade_df_order_detail']
    assert run['context']['selection']['metric_source_table']=='ec:dws_ec.dws_trade_order_detail'
    blocked=client.post('/api/development/runs',json=body|{
        'idempotency_key':'dwd-dws-excluded-1',
        'source_tables':['ec:dwd_ec.dwd_trade_df_order_detail']})
    assert blocked.status_code==422
    no_metric_source=client.post('/api/development/runs',json=body|{
        'idempotency_key':'dwd-dws-no-dws-1',
        'source_tables':['ec:dwd_ec.dwd_trade_df_order_sku_detail'],
        'excluded_tables':['ec:dws_ec.dws_trade_order_detail']})
    assert no_metric_source.status_code==422


@pytest.fixture
def gateway():
    state={'sql':None,'bad_evidence':False,'calls':[]}
    class Provider(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));state['calls'].append(body)
            schema=body.get('response_format',{}).get('json_schema',{}).get('name','')
            if body.get('tools'):schema=body['tools'][0]['function']['name']
            if 'Synonym' in schema:result={'synonyms':[]}
            elif schema:
                result={'terms':[{'name':'Order Item','description':'商品行金额',
                         'attributes':[{'source_column':'order_amt','display_name':'订单金额'},
                                       {'source_column':'order_time','display_name':'订单时间'}]}]}
            else:
                context=json.loads(body['messages'][-1]['content'])
                metric_source=context.get('metric_source_table')
                term=next((t['id'] for t in context['ontology_terms']
                           if metric_source in t.get('represents',[])),context['ontology_terms'][0]['id'])
                if state.get('attribute_source'):
                    term=context['ontology_terms'][0]['columns_attributes'][0]['id']
                if state.get('unknown_source'):term='nonexistent-attribute'
                predicate='aggregates_to'
                if state.get('wrong_role'):
                    term=next(a['id'] for a in context['ontology_terms'][0]['columns_attributes']
                              if a['column_id'].endswith('.order_time'))
                sql=state['sql'] or ("SELECT SUBSTRING(CAST(order_time AS STRING),1,10) AS business_date\n"
                    ",SUM(CAST(order_amt AS DECIMAL(38,2))) AS value\n"
                    "FROM dws_ec.dws_trade_order_detail\nWHERE data_dt = '2026-11-11'\n"
                    "AND order_create_type <> 10\n"
                    "AND SUBSTRING(CAST(order_time AS STRING),1,10) BETWEEN '2026-11-10' AND '2026-11-10'\n"
                    "GROUP BY SUBSTRING(CAST(order_time AS STRING),1,10) ORDER BY business_date LIMIT 32")
                result={'intent':'开发GMV日汇总','metric_id':'ec_gmv','clarifications':[],
                        'evidence_ids':['FAKE' if state['bad_evidence'] else 'E1'],
                        'steps':['明确商品行金额','按业务日期聚合','独立验数'],'sql':sql,
                        'relations':[{'source_id':term,'target_id':'metric:ec_gmv','predicate':predicate,'evidence_ids':['E1']}]}
            data=json.dumps({'id':'local-model-fixture','choices':[{'message':{'role':'assistant','content':json.dumps(result)},
                           'finish_reason':'stop','index':0}],'usage':{'total_tokens':100}}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(('127.0.0.1',0),Provider)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    state['url']=f'http://127.0.0.1:{server.server_port}/v1'
    yield state
    server.shutdown();server.server_close();thread.join()


def generated(client,gateway,requirement='开发电商 GMV 日汇总，沿用已确认口径',start='2026-11-10',source_tables=None,excluded_tables=None):
    client.post('/api/development/model',json={'base_url':gateway['url'],'model':'test-model',
                                             'api_key':'synthetic-model-test-key'})
    body={'requirement':requirement,
        'start':start,'end':'2026-11-10','partition':'2026-11-11',
        'idempotency_key':'integration-run-1'}
    if source_tables is not None:body['source_tables']=source_tables
    if excluded_tables is not None:body['excluded_tables']=excluded_tables
    run=client.post('/api/development/runs',json=body).json()
    result=client.post('/api/development/runs/'+run['id']+'/generate')
    assert result.status_code==200,result.text
    return result.json()


@pytest.mark.auto_ontology
def test_full_development_flow_executes_independent_cases_and_registers_pending_candidates(client,gateway):
    run=generated(client,gateway,'开发电商GMV日汇总，不扣退款，不额外限定已支付')
    assert run['state']=='generated'
    assert run['ontology']['semantic_layer']['terms'][0]['name']=='Order Item'
    assert run['receipts'][0]['origin']=='auto_ontology_term_extractor'
    response=client.post('/api/development/runs/'+run['id']+'/validate')
    assert response.status_code==200,response.text
    result=response.json()
    assert result['state']=='validated',result['validation']
    checks={x['id']:x for x in result['validation']['cases']}
    assert checks['amount_and_exclusions']['actual']==[{'business_date':'2026-11-10','value':'42.30'}]
    assert checks['empty']['actual']==[]
    assert checks['negative_amount']['actual']==[{'business_date':'2026-11-10','value':'80.00'}]
    assert result['validation']['passed'] is True
    registered=client.post('/api/development/runs/'+run['id']+'/candidates').json()
    assert registered['state']=='candidate_registered' and registered['published'] is False
    candidates=client.get('/api/ontology/candidates').json()['items']
    term = next(c for c in candidates if c['kind']=='term' and c['batch_id']==registered['candidate_batch']['id'])
    overview = client.get('/api/development/runs/'+run['id']+'/ontology-overview',
                          params={'entity':term['semantic_id']}).json()
    assert overview['entity']['id'] == term['id']
    assert overview['entity']['state'] == 'pending'
    assert any(c['kind']=='sql_attribute' for c in candidates)
    assert all(c['state']=='pending' and c['published'] is False for c in candidates)
    assert client.post('/api/development/runs/'+run['id']+'/candidates').json()['candidate_batch']==registered['candidate_batch']
    assert all('42.30' not in json.dumps(call) for call in gateway['calls'])


@pytest.mark.auto_ontology
def test_multi_table_auto_ontology_keeps_gmv_bound_to_dws_and_excludes_order_header(client,gateway):
    dwd='ec:dwd_ec.dwd_trade_df_order_sku_detail'
    dws='ec:dws_ec.dws_trade_order_detail'
    excluded='ec:dwd_ec.dwd_trade_df_order_detail'
    run=generated(client,gateway,source_tables=[dwd,dws],excluded_tables=[excluded])
    assert run['state']=='generated'
    assert run['context']['selection']['source_tables']==[dwd,dws]
    assert excluded in run['context']['selection']['excluded_tables']
    tables=[t for db in run['ontology']['data_layer']['databases']
            for schema in db['schemas'] for t in schema['tables']]
    assert [t['id'] for t in tables]==[dwd,dws]
    assert all(len(t['columns'])<=40 for t in tables)
    assert [t['represents'] for t in run['ontology']['semantic_layer']['terms']]==[[dwd],[dws]]
    validated=client.post('/api/development/runs/'+run['id']+'/validate').json()
    assert validated['state']=='validated'
    registered=client.post('/api/development/runs/'+run['id']+'/candidates').json()
    dws_term=next(t for t in registered['ontology']['semantic_layer']['terms'] if dws in t['represents'])
    sql_attribute=registered['ontology']['semantic_layer']['sql_attributes']['manual'][0]
    assert sql_attribute['term_id']==dws_term['id']
    assert registered['published'] is False and registered['graph_writes']==0


@pytest.mark.auto_ontology
def test_hallucinated_evidence_blocks_generated_plan(client,gateway):
    gateway['bad_evidence']=True
    run=generated(client,gateway)
    assert run['state']=='blocked'
    assert '方案缺少有效来源证据' in run['blocking_reasons']
    assert client.post('/api/development/runs/'+run['id']+'/candidates').status_code==409


@pytest.mark.auto_ontology
@pytest.mark.parametrize('attribute_source,unknown_source,expected',[(True,False,'generated'),(False,True,'blocked')])
def test_aggregation_accepts_registered_attribute_and_rejects_unknown_endpoint(client,gateway,attribute_source,unknown_source,expected):
    gateway.update(attribute_source=attribute_source,unknown_source=unknown_source)
    run=generated(client,gateway)
    assert run['state']==expected
    if expected=='blocked':
        assert '关系候选端点或类型无效' in run['blocking_reasons']
        assert client.post('/api/development/runs/'+run['id']+'/validate').status_code==409


def test_semantic_change_request_cannot_silently_replace_approved_gmv(client):
    response=client.post('/api/development/runs',json={'requirement':'开发电商净GMV，扣除退款',
        'start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11',
        'idempotency_key':'core-net-gmv-no-auto-ontology'})
    assert response.status_code==200,response.text
    run=response.json()
    assert run['state']=='blocked'
    assert any('口径变更' in s for s in run['blocking_reasons'])


@pytest.mark.auto_ontology
def test_valid_node_id_with_wrong_metric_role_is_blocked(client,gateway):
    gateway['wrong_role']=True
    run=generated(client,gateway)
    assert run['state']=='blocked'
    assert '属性与指标关系角色不匹配' in run['blocking_reasons']


@pytest.mark.auto_ontology
def test_multiple_business_days_are_tested_separately_without_duplicate_snapshot(client,gateway):
    gateway['sql']=("SELECT SUBSTRING(CAST(order_time AS STRING),1,10) AS business_date\n"
        ",SUM(CAST(order_amt AS DECIMAL(38,2))) AS value\n"
        "FROM dws_ec.dws_trade_order_detail WHERE data_dt='2026-11-11' AND order_create_type<>10\n"
        "AND SUBSTRING(CAST(order_time AS STRING),1,10) BETWEEN '2026-11-09' AND '2026-11-10'\n"
        "GROUP BY business_date ORDER BY business_date LIMIT 32")
    run=generated(client,gateway,start='2026-11-09')
    checked=client.post('/api/development/runs/'+run['id']+'/validate').json()
    assert checked['state']=='validated'
    case=next(c for c in checked['validation']['cases'] if c['id']=='multiple_days')
    assert case['actual']==[{'business_date':'2026-11-09','value':'12.30'},
                            {'business_date':'2026-11-10','value':'40.50'}]


@pytest.mark.auto_ontology
@pytest.mark.parametrize('sql',[
    "SELECT SUBSTRING(CAST(order_time AS STRING),1,10) AS business_date,SUM(order_amt) AS value FROM dws_ec.dws_trade_order_detail WHERE data_dt='2026-11-11' GROUP BY business_date ORDER BY business_date LIMIT 32",
    "SELECT SUBSTRING(CAST(order_time AS STRING),1,10) AS business_date,SUM(order_amt)*2 AS value FROM dws_ec.dws_trade_order_detail WHERE data_dt='2026-11-11' AND order_create_type<>10 GROUP BY business_date ORDER BY business_date LIMIT 32",
    'DELETE FROM dws_ec.dws_trade_order_detail',
    'SELECT read_csv_auto(\'https://example.com/private\') AS business_date,1 AS value',
])
def test_wrong_amount_or_unsafe_sql_fails_and_cannot_register(client,gateway,sql):
    gateway['sql']=sql
    run=generated(client,gateway)
    checked=client.post('/api/development/runs/'+run['id']+'/validate').json()
    assert checked['state']=='validation_failed'
    assert checked['validation']['passed'] is False
    assert client.post('/api/development/runs/'+run['id']+'/candidates').status_code==409


def test_model_credentials_and_development_write_permissions(client):
    client.post('/api/users',json={'username':'reader','password':'development-test-password',
                                 'role':'reader','groups':['team']})
    client.post('/api/logout');client.post('/api/login',json={'username':'reader','password':'development-test-password'})
    assert client.get('/api/development/model').status_code==200
    assert client.post('/api/development/model',json={'base_url':'https://model.example.invalid/v1',
        'model':'test','api_key':'synthetic-model-key'}).status_code==403
    assert client.post('/api/development/runs',json={'requirement':'开发GMV日汇总','start':'2026-11-10',
        'end':'2026-11-10','partition':'2026-11-11','idempotency_key':'reader-test-1'}).status_code==403


class WarehouseFixture:
    def __init__(self):
        self.calls=[];self.candidate='42.30';self.baseline='42.30';self.error=None;self.empty=False
        self.candidate_rows=None;self.baseline_rows=None;self.started=None;self.release=None
    def execute(self,sql,cancelled):
        from decimal import Decimal
        self.calls.append(sql)
        if self.started:self.started.set();self.release.wait(10)
        if self.error:raise self.error
        if self.empty:return []
        values=self.baseline_rows if 'source_rows' in sql else self.candidate_rows
        if values is not None:return values
        row={'business_date':'2026-11-10','value':Decimal(self.baseline if 'source_rows' in sql else self.candidate)}
        if 'source_rows' in sql:row.update(source_rows=5,null_values=1,invalid_values=0)
        return [row]


@pytest.fixture
def warehouse_client(tmp_path,keyring):
    warehouse=WarehouseFixture()
    with TestClient(create_app(tmp_path/'warehouse-workspace',run_workers=False,
                              model_keyring=keyring,warehouse=warehouse),headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'developer','password':'development-test-password'})
        yield c,warehouse


@pytest.mark.auto_ontology
def test_generated_sql_is_compared_with_independent_warehouse_baseline_and_receipt_is_idempotent(warehouse_client,gateway):
    client,warehouse=warehouse_client
    run=generated(client,gateway)
    assert client.post('/api/development/runs/'+run['id']+'/validate').json()['state']=='validated'
    path='/api/development/runs/'+run['id']+'/warehouse-validate'
    response=client.post(path)
    assert response.status_code==200,response.text
    value=response.json();receipt=value['warehouse_validation']
    assert receipt['status']=='passed' and receipt['passed'] is True
    assert receipt['rows']==[{'business_date':'2026-11-10','actual':'42.30','expected':'42.30','passed':True,
                             'actual_present':True,'expected_present':True}]
    assert value['warehouse_queries']==2 and len(warehouse.calls)==2
    assert receipt['candidate_sql']==run['plan']['sql']
    assert 'invalid_values' in receipt['baseline_sql'] and receipt['validation_hash']
    assert client.post(path).json()['warehouse_validation']==receipt
    assert len(warehouse.calls)==2


@pytest.mark.auto_ontology
@pytest.mark.parametrize('mode,status',[('different','different'),('empty','no_data'),('unknown','outcome_unknown')])
def test_failed_or_empty_real_reconciliation_cannot_be_registered_or_replayed(warehouse_client,gateway,mode,status):
    from kgsp.warehouse import WarehouseError
    client,warehouse=warehouse_client
    run=generated(client,gateway)
    client.post('/api/development/runs/'+run['id']+'/validate')
    if mode=='different':warehouse.candidate='42.31'
    elif mode=='empty':warehouse.empty=True
    else:warehouse.error=WarehouseError('remote_state_unknown','执行结果未知','outcome_unknown')
    path='/api/development/runs/'+run['id']+'/warehouse-validate'
    response=client.post(path)
    assert response.status_code==200,response.text
    receipt=response.json()['warehouse_validation']
    assert receipt['status']==status and receipt['passed'] is False
    calls=len(warehouse.calls)
    assert client.post(path).status_code==409
    assert len(warehouse.calls)==calls
    assert client.post('/api/development/runs/'+run['id']+'/candidates').status_code==409


@pytest.mark.auto_ontology
def test_real_warehouse_queries_require_validation_and_reviewer_role(warehouse_client,gateway):
    client,warehouse=warehouse_client
    run=generated(client,gateway)
    path='/api/development/runs/'+run['id']+'/warehouse-validate'
    assert client.post(path).status_code==409
    assert warehouse.calls==[]
    client.post('/api/users',json={'username':'agent-reader','password':'development-test-password','role':'agent','groups':['team']})
    client.post('/api/logout');client.post('/api/login',json={'username':'agent-reader','password':'development-test-password'})
    assert client.post(path).status_code in {403,404}
    assert client.post('/api/development/runs/'+run['id']+'/warehouse-retry',json={'expected_started':1}).status_code in {403,404}
    assert warehouse.calls==[]


@pytest.mark.auto_ontology
@pytest.mark.parametrize('bad',[{'business_date':'2026-11-10','value':42.3},
                              {'business_date':'2026-11-12','value':'42.30'},
                              {'business_date':'2026-11-10','value':'NaN'}])
def test_real_reconciliation_rejects_float_dates_and_nonfinite_amounts(warehouse_client,gateway,bad):
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    warehouse.candidate_rows=[bad]
    value=client.post('/api/development/runs/'+run['id']+'/warehouse-validate').json()['warehouse_validation']
    assert value['status']=='failed' and value['passed'] is False


@pytest.mark.auto_ontology
def test_all_null_amount_is_preserved_in_real_reconciliation(warehouse_client,gateway):
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    warehouse.candidate_rows=[{'business_date':'2026-11-10','value':None}]
    warehouse.baseline_rows=[{'business_date':'2026-11-10','value':None,'source_rows':1,'null_values':1,'invalid_values':0}]
    receipt=client.post('/api/development/runs/'+run['id']+'/warehouse-validate').json()['warehouse_validation']
    assert receipt['passed'] is True and receipt['rows'][0]['actual'] is None
    assert receipt['warnings']


@pytest.mark.auto_ontology
def test_real_reconciliation_rejects_invalid_source_values(warehouse_client,gateway):
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    warehouse.baseline_rows=[{'business_date':'2026-11-10','value':'42.30','source_rows':5,'null_values':1,'invalid_values':1}]
    receipt=client.post('/api/development/runs/'+run['id']+'/warehouse-validate').json()['warehouse_validation']
    assert receipt['status']=='failed' and receipt['error_code']=='invalid_values'


@pytest.mark.auto_ontology
def test_concurrent_reconciliation_does_not_submit_duplicate_queries(warehouse_client,gateway):
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    warehouse.started=threading.Event();warehouse.release=threading.Event()
    path='/api/development/runs/'+run['id']+'/warehouse-validate'
    responses=[]
    thread=threading.Thread(target=lambda:responses.append(client.post(path)))
    thread.start()
    try:
        assert warehouse.started.wait(5)
        assert client.post(path).status_code==409
        assert client.post('/api/development/runs/'+run['id']+'/candidates').status_code==409
        assert len(warehouse.calls)==1
    finally:warehouse.release.set();thread.join(10)
    assert responses[0].json()['warehouse_validation']['status']=='passed'


@pytest.mark.auto_ontology
def test_connection_failure_can_be_explicitly_retried_with_preserved_receipt_and_no_model_call(warehouse_client,gateway):
    from kgsp.warehouse import WarehouseError
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    root='/api/development/runs/'+run['id']
    warehouse.error=WarehouseError('connection_failed','连接失败')
    failed=client.post(root+'/warehouse-validate').json()
    previous=failed['warehouse_validation']
    model_calls=len(gateway['calls'])
    warehouse.error=None
    body={'expected_started':previous['started']}
    response=client.post(root+'/warehouse-retry',json=body)
    assert response.status_code==200,response.text
    retried=response.json()
    assert retried['warehouse_validation']['passed'] is True
    assert retried['warehouse_validation_history']==[previous]
    assert retried['warehouse_validation']['candidate_sql']==previous['candidate_sql']
    assert retried['warehouse_validation']['validation_hash']==previous['validation_hash']
    assert retried['plan']==run['plan'] and retried['ontology']==run['ontology']
    assert retried['warehouse_queries']==2 and len(warehouse.calls)==3
    assert len(gateway['calls'])==model_calls
    assert client.post(root+'/warehouse-retry',json=body).json()['warehouse_validation']==retried['warehouse_validation']
    assert len(warehouse.calls)==3
    assert retried['published'] is False and retried['graph_writes']==0


@pytest.mark.auto_ontology
def test_retry_is_bound_to_current_failure_and_claims_running_attempt_once(warehouse_client,gateway):
    from kgsp.warehouse import WarehouseError
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    root='/api/development/runs/'+run['id']
    warehouse.error=WarehouseError('connection_failed','连接失败')
    first=client.post(root+'/warehouse-validate').json()['warehouse_validation']
    body={'expected_started':first['started']}
    assert client.post(root+'/warehouse-retry',json=body).json()['warehouse_validation']['status']=='failed'
    assert client.post(root+'/warehouse-retry',json=body).status_code==409
    assert len(warehouse.calls)==2
    second=client.get(root).json()['warehouse_validation']
    body={'expected_started':second['started']}
    warehouse.error=None;warehouse.started=threading.Event();warehouse.release=threading.Event()
    responses=[]
    thread=threading.Thread(target=lambda:responses.append(client.post(root+'/warehouse-retry',json=body)))
    thread.start()
    try:
        assert warehouse.started.wait(5)
        assert client.post(root+'/warehouse-retry',json=body).status_code==409
        assert client.post(root+'/candidates').status_code==409
        assert len(warehouse.calls)==3
    finally:warehouse.release.set();thread.join(10)
    assert responses[0].json()['warehouse_validation']['passed'] is True
    assert len(responses[0].json()['warehouse_validation_history'])==2


@pytest.mark.auto_ontology
@pytest.mark.parametrize('mode',['different','empty','unknown','invalid'])
def test_retry_does_not_override_data_failure_or_unconfirmed_remote_state(warehouse_client,gateway,mode):
    from kgsp.warehouse import WarehouseError
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    root='/api/development/runs/'+run['id']
    if mode=='different':warehouse.candidate='42.31'
    elif mode=='empty':warehouse.empty=True
    elif mode=='unknown':warehouse.error=WarehouseError('remote_state_unknown','未知','outcome_unknown')
    else:warehouse.candidate_rows=[{'business_date':'2026-11-10','value':'NaN'}]
    receipt=client.post(root+'/warehouse-validate').json()['warehouse_validation']
    calls=len(warehouse.calls)
    assert client.post(root+'/warehouse-retry',json={'expected_started':receipt['started']}).status_code==409
    assert len(warehouse.calls)==calls
    assert client.post(root+'/candidates').status_code==409


@pytest.mark.auto_ontology
def test_retry_rejects_changed_validated_sql_without_losing_failure_evidence(warehouse_client,gateway):
    from kgsp.warehouse import WarehouseError
    client,warehouse=warehouse_client
    run=generated(client,gateway);client.post('/api/development/runs/'+run['id']+'/validate')
    root='/api/development/runs/'+run['id']
    warehouse.error=WarehouseError('connection_failed','连接失败')
    failed=client.post(root+'/warehouse-validate').json()
    previous=failed['warehouse_validation']
    original_sql=failed['plan']['sql']
    failed['plan']['sql']=original_sql.replace(' AS value',' * 2 AS value')
    assert failed['plan']['sql']!=original_sql
    with client.app.state.store.transaction() as db:
        db.execute('UPDATE kp_development_runs SET payload=? WHERE id=?',(json.dumps(failed),run['id']))
    response=client.post(root+'/warehouse-retry',json={'expected_started':previous['started']})
    assert response.status_code==409,response.text
    assert len(warehouse.calls)==1
    assert client.get(root).json()['warehouse_validation']==previous


@pytest.mark.auto_ontology
def test_ontology_extraction_uses_auto_ontology_without_inventing_a_gmv_sql_plan(client,gateway):
    client.post('/api/development/model',json={'base_url':gateway['url'],'model':'test-model',
        'api_key':'synthetic-model-test-key'})
    body={'requirement':'抽取电商 DWD/DWS 本体与指标候选','start':'2026-11-10','end':'2026-11-10',
        'partition':'2026-11-11','idempotency_key':'ontology-only-without-gmv',
        'source_tables':['ec:dwd_ec.dwd_trade_df_order_sku_detail','ec:dws_ec.dws_trade_order_detail']}
    prepared=client.post('/api/development/runs',json=body).json()
    assert prepared['state']=='prepared' and prepared['mode']=='ontology_only'
    assert prepared['context']['metric'] is None
    path='/api/development/runs/'+prepared['id']
    response=client.post(path+'/generate')
    assert response.status_code==200,response.text
    run=response.json()
    assert run['state']=='ontology_generated' and run['ontology']['semantic_layer']['terms']
    assert run['plan'] is None and run['validation'] is None
    assert all(c.get('tools') or c.get('response_format') for c in gateway['calls'])
    assert client.post(path+'/validate').status_code==409
    assert client.post(path+'/warehouse-validate').status_code==409
    registered=client.post(path+'/candidates')
    assert registered.status_code==200,registered.text
    assert registered.json()['state']=='candidate_registered' and registered.json()['published'] is False
    assert registered.json()['plan'] is None
