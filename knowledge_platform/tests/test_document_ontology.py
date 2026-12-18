"""Document ontology acceptance via HTTP; only the external provider is simulated."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app
from kgsp.kb.worker import execute


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path/'workspace', run_workers=False),
                    headers={'Origin':'http://testserver'}) as c:
        c.post('/api/setup',json={'username':'doc-reviewer','password':'document-test-password'})
        yield c


def upload(client, text='订单包含商品，GMV按订单金额汇总，不限定已支付。', auto=False, filename='GMV需求.md'):
    response=client.post('/api/uploads',params={'filename':filename,'auto_ontology':auto},content=text.encode())
    assert response.status_code==200,response.text
    # Drive the real background ingestion boundary without polling wall-clock time.
    k=client.app.state.document_ontology.knowledge
    while job:=k.claim():execute(k,job)
    docs=client.get('/api/knowledge').json()['items']
    return next(d for d in docs if d['source_id']==response.json()['id'])


def test_document_queues_once_and_waits_for_model_without_losing_evidence(client):
    doc=upload(client)
    path='/api/knowledge/'+doc['id']+'/ontology'
    body={'revision_id':doc['latest_revision']}
    response=client.post(path,json=body)
    assert response.status_code==200,response.text
    run=response.json()
    assert run['state']=='awaiting_model' and run['published'] is False
    assert run['evidence'][0]['locator']=='行 1–1 · 字符 1–25'
    assert run['evidence'][0]['quote']=='订单包含商品，GMV按订单金额汇总，不限定已支付。'
    assert run['evidence'][0]['revision_id']==doc['latest_revision']
    assert client.post(path,json=body).json()['id']==run['id']
    assert client.get(path).json()['runs'][0]['id']==run['id']
    assert client.get('/api/ontology/candidates').json()['items']==[]


@pytest.fixture
def provider():
    state={'calls':[], 'mode':'valid'}
    class Provider(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['calls'].append(body)
            context=json.loads(body['messages'][-1]['content'])
            ref={'evidence_id':context['evidence'][0]['evidence_id'],'quote':'订单包含商品'}
            items=[{'id':'order','kind':'entity','name':'订单','description':'交易订单','evidence':[ref]},
                   {'id':'product','kind':'entity','name':'商品','description':'订单中的商品','evidence':[ref]},
                   {'id':'contains','kind':'relation','name':'包含','description':'订单包含商品',
                    'subject_id':'order','target_id':'product','predicate':'包含','evidence':[ref]}]
            result={'items':items,'uncertainties':['物理表绑定仍需核实']}
            if state['mode']=='bad_quote':items[0]['evidence'][0]={'evidence_id':ref['evidence_id'],'quote':'不存在的原文'}
            if state['mode']=='bad_id':items[0]['evidence'][0]={'evidence_id':'made-up','quote':'订单包含商品'}
            if state['mode']=='dangling':items[2]['target_id']='missing'
            if state['mode']=='duplicate':items[1]['id']='order'
            if state['mode']=='inject_approval':items[0]['approved']=True
            if state['mode'] in {'span','bad_span'}:
                span=context.get('evidence_spans',[{'span_id':'missing-span'}])[0]['span_id']
                for item in items:item['evidence']=[{'span_id':span if state['mode']=='span' else 'outside-span'}]
            if state['mode']=='unknown':
                items.append({'id':'unknown_rule','kind':'rule','name':'未知规则','description':'订单包含商品',
                    'subject_id':'order','evidence':[ref]})
            if state['mode']=='conflict':
                items.append({'id':'paid','kind':'rule','name':'GMV支付范围','description':'仅统计已支付',
                    'subject_id':'order','metric_id':'ec_gmv','check_key':'paid_only','value':True,
                    'evidence':[{'evidence_id':ref['evidence_id'],'quote':'GMV仅统计已支付订单'}]})
            if state['mode'] in {'unrelated_metric','unrelated_metric_mention'}:
                other_ref=[{'evidence_id':ref['evidence_id'],'quote':
                    '商品成交额不同于GMV' if state['mode']=='unrelated_metric_mention' else '商品成交额是商品明细金额汇总'}]
                items[:]=[
                    {'id':'other','kind':'metric','name':'商品成交额','description':'另一项指标','evidence':other_ref},
                    {'id':'sum_rule','kind':'rule','name':'汇总方式','description':'按金额汇总',
                     'subject_id':'other','metric_id':'ec_gmv','check_key':'aggregation','value':'sum','evidence':other_ref}]
            if state.get('hook'):state['hook']()
            data=json.dumps({'id':'document-provider-fixture','choices':[{'message':{'content':json.dumps(result)}}],
                             'usage':{'total_tokens':100}}).encode()
            self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(('127.0.0.1',0),Provider)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    state['url']=f'http://127.0.0.1:{server.server_port}/v1'
    yield state
    server.shutdown();server.server_close();thread.join()


def configure(client,provider):
    assert client.post('/api/development/model',json={'base_url':provider['url'],'model':'document-test',
        'api_key':'synthetic-document-provider-key'}).status_code==200


def test_new_explicit_document_task_is_not_starved_by_old_awaiting_model_backlog(client,provider):
    old=upload(client,'订单包含商品。旧的待模型资料。')
    old_path='/api/knowledge/'+old['id']+'/ontology'
    assert client.post(old_path,json={'revision_id':old['latest_revision']}).json()['state']=='awaiting_model'
    configure(client,provider)
    new=upload(client,'订单包含商品。新提交的本体验证资料。')
    new_path='/api/knowledge/'+new['id']+'/ontology'
    assert client.post(new_path,json={'revision_id':new['latest_revision']}).json()['state']=='queued'
    assert client.app.state.document_ontology.step()
    assert client.get(new_path).json()['runs'][0]['state']=='succeeded'
    assert client.get(old_path).json()['runs'][0]['state']=='awaiting_model'


def extract(client,provider,text='订单包含商品，GMV按订单金额汇总，不限定已支付。'):
    configure(client,provider)
    doc=upload(client,text,auto=True)
    assert client.app.state.document_ontology.step()
    result=client.get('/api/knowledge/'+doc['id']+'/ontology')
    assert result.status_code==200,result.text
    return doc,result.json()['runs'][0]


def test_import_automatically_extracts_evidenced_entities_and_relation_into_candidates(client,provider):
    doc,run=extract(client,provider)
    assert run['state']=='succeeded',run
    assert run['result']['receipt']['response_id']=='document-provider-fixture'
    items=client.get('/api/ontology/candidates').json()['items']
    assert len(items)==3
    assert all(item['source_document_name']==doc['name'] for item in items)
    relation=next(c for c in items if c['kind']=='doc_relation')
    assert relation['payload']['subject_id']=='order' and relation['payload']['target_id']=='product'
    quote=relation['evidence']['refs'][0]
    assert quote['quote']=='订单包含商品' and quote['revision_id']==doc['latest_revision']
    assert quote['locator']=='行 1–1 · 字符 1–25' and len(quote['sha256'])==64
    assert relation['published'] is False and relation['executable'] is False
    assert relation['evidence_status']=='current'
    assert all(c['state']=='pending' for c in items)
    assert client.app.state.document_ontology.step() is False
    assert len(provider['calls'])==1
    # Existing candidate decision API must work with the new governed kind.
    approved=client.post('/api/ontology/candidates/'+relation['id']+'/decision',json={
        'expected_hash':relation['content_hash'],'approve':True,'reason':'核查原文关系','evidence_note':'原文逐字引用仅作候选依据'})
    assert approved.status_code==200,approved.text
    assert approved.json()['published'] is False


def test_server_selected_span_citations_preserve_exact_json_text_and_reject_unknown_ids(client,provider):
    provider['mode']='span'
    raw=json.dumps({'definition':'订单包含商品','query':'SELECT amount\nFROM dwd_ec.orders'},ensure_ascii=False)
    doc,run=extract(client,provider,raw)
    assert run['state']=='succeeded',run
    item=client.get('/api/ontology/candidates').json()['items'][0]
    assert item['evidence']['refs'][0]['quote'] in raw
    assert run['result']['receipt']['citation_protocol']=='server_span_selection_v1'
    provider['mode']='bad_span'
    _,failed=extract(client,provider,raw+'\n')
    assert failed['state']=='blocked' and failed['batch_id'] is None
    assert failed['result']['receipt']['response_id']=='document-provider-fixture'
    assert failed['result']['receipt']['usage']['total_tokens']==100
    assert failed['result']['impact']['candidates']==[]


@pytest.mark.parametrize('mode',['bad_quote','bad_id','dangling','duplicate','inject_approval'])
def test_invalid_model_output_is_atomically_blocked_without_partial_candidates(client,provider,mode):
    provider['mode']=mode
    _,run=extract(client,provider)
    assert run['state']=='blocked' and run['batch_id'] is None,run
    assert client.get('/api/ontology/candidates').json()['items']==[]
    assert client.app.state.document_ontology.step() is False
    assert len(provider['calls'])==1


def test_gmv_conflict_is_bound_to_both_sides_and_cannot_be_approved(client,provider):
    provider['mode']='conflict'
    _,run=extract(client,provider,'订单包含商品。GMV仅统计已支付订单。')
    assert run['state']=='succeeded',run
    rule=next(c for c in client.get('/api/ontology/candidates').json()['items'] if c['kind']=='doc_rule')
    check=rule['evidence']['check']
    assert check['status']=='conflict'
    assert check['baseline'] is False and check['candidate'] is True
    assert check['baseline_evidence'] and check['baseline_hash']
    response=client.post('/api/ontology/candidates/'+rule['id']+'/decision',json={
        'expected_hash':rule['content_hash'],'approve':True,'reason':'尝试批准冲突','evidence_note':'不能覆盖旧规则'})
    assert response.status_code==409,response.text
    assert next(c for c in client.get('/api/ontology/candidates').json()['items'] if c['id']==rule['id'])['state']=='pending'


def test_candidate_names_require_matching_source_and_document_even_within_one_batch(client,provider):
    doc,_=extract(client,provider)
    records=client.get('/api/ontology/candidates').json()['items']
    wrong_source, missing_object, unchanged=records
    with client.app.state.document_ontology.store.transaction() as db:
        for item,changes in [(wrong_source,{'source_id':'other'}),(missing_object,{'object_id':None})]:
            db.execute('UPDATE ontology_candidates SET evidence_json=? WHERE id=?',
                       (json.dumps(item['evidence'] | changes),item['id']))
    records=client.get('/api/ontology/candidates').json()['items']
    assert {item['id']:item['source_document_name'] for item in records} == {
        wrong_source['id']:None, missing_object['id']:None, unchanged['id']:doc['name'],
    }


def test_document_new_version_invalidates_old_candidates_and_queues_impact_analysis(client,provider):
    doc,first=extract(client,provider)
    candidate=client.get('/api/ontology/candidates').json()['items'][0]
    source=next(s for s in client.get('/api/sources').json() if s['id']==doc['source_id'])
    from pathlib import Path
    Path(source['root']).write_text('订单包含商品。第二版新增订单退款要求。')
    stale=client.get('/api/ontology/candidates').json()['items'][0]
    assert stale['evidence_status']=='stale'
    response=client.post('/api/ontology/candidates/'+candidate['id']+'/decision',json={
        'expected_hash':candidate['content_hash'],'approve':True,'reason':'旧版本','evidence_note':'不得批准过期证据'})
    assert response.status_code==409
    assert client.post('/api/sources/'+source['id']+'/scan').status_code==200
    k=client.app.state.document_ontology.knowledge
    while job:=k.claim():execute(k,job)
    assert client.app.state.document_ontology.step()
    runs=client.get('/api/knowledge/'+doc['id']+'/ontology').json()['runs']
    latest=runs[0]
    assert latest['revision_id']!=first['revision_id'] and latest['state']=='succeeded'
    assert latest['result']['impact']['previous_batches']==[first['batch_id']]
    assert candidate['id'] in {i['id'] for i in latest['result']['impact']['candidates']}


def test_source_changes_during_model_call_discard_late_result(client,provider):
    configure(client,provider)
    doc=upload(client,auto=True)
    provider['hook']=lambda:client.patch('/api/sources/'+doc['source_id'],json={'enabled':False,'groups':['team']})
    assert client.app.state.document_ontology.step()
    assert client.get('/api/ontology/candidates').json()['items']==[]
    assert client.get('/api/knowledge/'+doc['id']+'/ontology').status_code==404
    assert len(provider['calls'])==1


def test_reader_and_other_source_group_cannot_read_or_start_document_extraction(client,provider):
    doc,_=extract(client,provider)
    path='/api/knowledge/'+doc['id']+'/ontology'
    for role,groups in [('reader',['team']),('reviewer',['team','other'])]:
        assert client.post('/api/users',json={'username':role,'password':'document-test-password','role':role,'groups':groups}).status_code==200
    # Narrow the document to other; this leaves the team-only reader out.
    client.patch('/api/sources/'+doc['source_id'],json={'enabled':True,'groups':['other']})
    client.post('/api/logout');client.post('/api/login',json={'username':'reader','password':'document-test-password'})
    assert client.get(path).status_code==403
    assert client.post(path,json={'revision_id':doc['latest_revision']}).status_code==403
    assert client.get('/api/ontology/candidates').json()['items']==[]
    client.post('/api/logout');client.post('/api/login',json={'username':'reviewer','password':'document-test-password'})
    assert client.get(path).status_code==200
    assert len(client.get('/api/ontology/candidates').json()['items'])==3


def test_missing_model_configuration_can_resume_and_explicit_retry_preserves_task(client,provider):
    doc=upload(client,auto=True)
    assert client.app.state.document_ontology.step() is False
    path='/api/knowledge/'+doc['id']+'/ontology'
    run=client.get(path).json()['runs'][0]
    assert run['state']=='awaiting_model'
    configure(client,provider);provider['mode']='bad_quote'
    assert client.app.state.document_ontology.step()
    assert client.get(path).json()['runs'][0]['state']=='blocked'
    provider['mode']='valid'
    assert client.post('/api/document-ontology/runs/'+run['id']+'/retry').status_code==200
    assert client.app.state.document_ontology.step()
    assert client.get(path).json()['runs'][0]['state']=='succeeded'
    assert client.get(path).json()['runs'][0]['id']==run['id']
    assert len(provider['calls'])==2


def test_unknown_rule_cannot_be_approved(client,provider):
    provider['mode']='unknown'
    _,run=extract(client,provider)
    assert run['state']=='succeeded'
    rule=next(c for c in client.get('/api/ontology/candidates').json()['items'] if c['kind']=='doc_rule')
    assert rule['evidence']['check']['status']=='unknown'
    assert client.post('/api/ontology/candidates/'+rule['id']+'/decision',json={
        'expected_hash':rule['content_hash'],'approve':True,'reason':'审核','evidence_note':'缺少可检查契约'}).status_code==409


def test_automatic_extraction_surfaces_oversized_document(client):
    doc=upload(client,('测试文本内容'*120+'\n')*240,auto=True)
    assert client.app.state.document_ontology.step() is False
    run=client.get('/api/knowledge/'+doc['id']+'/ontology').json()['runs'][0]
    assert run['state']=='failed' and '超限' in run['error']
    assert client.post('/api/document-ontology/runs/'+run['id']+'/retry').status_code==409


@pytest.mark.parametrize('mode,text',[
    ('unrelated_metric','商品成交额是商品明细金额汇总。'),
    ('unrelated_metric_mention','商品成交额不同于GMV。'),
])
def test_unrelated_metric_cannot_claim_gmv_baseline_from_model_identifier_alone(client,provider,mode,text):
    provider['mode']=mode
    _,run=extract(client,provider,text)
    assert run['state']=='succeeded'
    rule=next(c for c in client.get('/api/ontology/candidates').json()['items'] if c['kind']=='doc_rule')
    assert rule['evidence']['check']['status']=='unknown'
    assert 'GMV' in rule['evidence']['check']['message']
    response=client.post('/api/ontology/candidates/'+rule['id']+'/decision',json={
        'expected_hash':rule['content_hash'],'approve':True,'reason':'相同汇总方法不代表同一指标','evidence_note':'原文没有GMV指标身份依据'})
    assert response.status_code==409


def test_frozen_card_table_evidence_is_read_only_and_bound_to_the_source(client,provider):
    configure(client,provider)
    card={'kind':'card','external_id':7,'description':'订单包含商品',
          'dataset_query':{'type':'native','native':{'query':
              'SELECT o.id FROM ec.orders o LEFT JOIN ec.refunds r '
              'ON r.order_id = o.id AND r.tenant_id = o.tenant_id'}},
          'lineage':{'tables':['bogus.untrusted']}}
    raw=json.dumps(card,ensure_ascii=False)
    doc=upload(client,raw,auto=True,filename='card-7.json')
    assert client.app.state.document_ontology.step()
    items=client.get('/api/ontology/candidates').json()['items']
    entity=next(c for c in items if c['kind']=='doc_entity')
    path='/api/ontology/candidates/'+entity['id']+'/source-tables'
    report=client.get(path).json()
    assert report['status']=='verified_sql'
    assert report['tables']==['ec.orders','ec.refunds']
    assert report['joins']==['r.order_id = o.id AND r.tenant_id = o.tenant_id']
    assert report['source']=='card-7.json' and report['revision_id']==doc['latest_revision']
    assert report['evidence_status']=='current'
    relation=next(c for c in items if c['kind']=='doc_relation')
    assert client.get('/api/ontology/candidates/'+relation['id']+'/source-tables').status_code==404
    with client.app.state.document_ontology.store.transaction() as db:
        db.execute('UPDATE evidence SET text=replace(text,?,?) WHERE revision_id=?',
                   ('ec.orders','other.orders',doc['latest_revision']))
    blocked=client.get(path).json()
    assert blocked['status']=='unavailable' and blocked['tables']==[] and blocked['joins']==[]
    client.patch('/api/sources/'+doc['source_id'],json={'enabled':False,'groups':['team']})
    assert client.get(path).status_code==404
