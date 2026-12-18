"""Governed ontology behavior at the authenticated HTTP and source-file seams."""
from test_semantic_services import client, remote, activated
import pytest

ROOT='/api/semantic/v1/ontology'


def evidence(client):
    docs=client.get('/api/knowledge').json()['items']
    doc=next(d for d in docs if d['has_current'])
    content=client.get('/api/knowledge/'+doc['id']+'/versions/'+doc['active_revision']).json()
    return content['blocks'][0]['id']


def test_draft_binds_server_evidence_and_approval_is_revision_specific(client):
    eid=evidence(client)
    body={'semantic_id':'biz:order','kind':'entity','name':'订单',
        'definition':{'description':'一次交易承诺','identity':['tenant_id','new_order_no']},
        'evidence_ids':[eid],'depends_on':[]}
    response=client.post(ROOT+'/revisions',json=body)
    assert response.status_code==200,response.text
    draft=response.json()
    assert draft['state']=='draft' and draft['evidence'][0]['evidence_id']==eid
    assert draft['evidence'][0]['quote'] and draft['evidence'][0]['sha256']
    assert client.post(ROOT+'/revisions/'+draft['id']+'/approve',json={
        'expected_hash':'0'*64,'reason':'核对对象身份和来源'}).status_code==409
    approved=client.post(ROOT+'/revisions/'+draft['id']+'/approve',json={
        'expected_hash':draft['content_hash'],'reason':'核对对象身份和来源'})
    assert approved.status_code==200,approved.text
    assert approved.json()['state']=='approved'
    assert approved.json()['is_current_head'] is True and draft['is_current_head'] is False
    changed=client.post(ROOT+'/revisions',json=body|{'name':'业务订单'}).json()
    assert changed['id']!=draft['id'] and changed['state']=='draft'
    assert client.get(ROOT+'/revisions/'+draft['id']).json()['state']=='approved'
    assert client.post(ROOT+'/revisions',json=body|{'evidence_ids':['forged']} ).status_code==404


def approved(client,sid,kind='entity',definition=None,deps=None):
    r=client.post(ROOT+'/revisions',json={'semantic_id':sid,'kind':kind,'name':sid,
        'definition':definition or {'description':'业务身份','identity':['tenant_id','id']},
        'evidence_ids':[evidence(client)],'depends_on':deps or []})
    assert r.status_code==200,r.text
    value=r.json()
    decision=client.post(ROOT+'/revisions/'+value['id']+'/approve',json={
        'expected_hash':value['content_hash'],'reason':'测试审核来源及必要依赖'})
    assert decision.status_code==200,decision.text
    return decision.json()


def test_relation_endpoints_and_transitive_source_closure_are_mandatory(client):
    order=approved(client,'biz:order')
    sku=approved(client,'biz:sku')
    relation=approved(client,'biz:order_sku','relation',{
        'description':'订单包含商品行','source':'biz:order','target':'biz:sku',
        'cardinality':'one_to_many','keys':[{'source':'tenant_id','target':'tenant_id'},
            {'source':'new_order_no','target':'new_order_no'}],'temporal':'same_snapshot'})
    assert set(relation['depends_on'])=={'biz:order','biz:sku'}
    release=activated(client)
    records=client.get('/api/semantic/v1/releases/'+release['id']).json()['records']
    link=next(r for r in records if r['id']=='biz:order_sku')
    assert link['maturity']=='confirmed' and link['source']=='biz:order'
    live=client.get(ROOT+'/live-revisions').json()['items']
    assert next(r for r in live if r['semantic_id']=='biz:order_sku')['relation_endpoints']=={'source':'biz:order','target':'biz:sku'}
    assert all('relation_endpoints' not in r for r in live if r['kind']=='entity')
    # Revising an endpoint revokes its dependent relation and old release facts.
    approved(client,'biz:order',definition={'description':'订单新身份','identity':['tenant_id','new_order_no']})
    versions=[row for row in client.get(ROOT+'/revisions').json()['items'] if row['semantic_id']=='biz:order']
    assert len(versions)==2 and sum(row['is_current_head'] for row in versions)==1
    assert client.get(ROOT+'/revisions/'+order['id']).json()['is_current_head'] is False
    remaining=client.get('/api/semantic/v1/releases/'+release['id']).json()['records']
    assert not {'biz:order','biz:order_sku'}&{r['id'] for r in remaining}
    assert 'biz:order_sku' not in client.get(ROOT+'/live-revisions').text
    denied=client.post('/api/semantic/v1/releases',json={'reason':'旧关系依赖不能再次静默发布'})
    assert denied.status_code==409,denied.text


def test_action_is_a_typed_reviewed_contract_never_arbitrary_execution(client):
    approved(client,'biz:order')
    base={'semantic_id':'biz:refund','kind':'action','name':'发起退款',
        'definition':{'description':'提交退款申请','subject':'biz:order','preconditions':['支付成功'],
            'inputs':{'order_no':'string','amount':'decimal_yuan'},'outputs':{'request_id':'string'},
            'execution_level':'external_approval'},'evidence_ids':[evidence(client)]}
    action=client.post(ROOT+'/revisions',json=base)
    assert action.status_code==200,action.text
    assert action.json()['depends_on']==['biz:order']
    assert client.post(ROOT+'/revisions',json=base|{'definition':base['definition']|{'sql':'DELETE FROM orders'}}).status_code==400
    assert client.post(ROOT+'/execute',json={'action_id':'biz:refund'}).status_code in {404,405}
    assert client.post(ROOT+'/revisions',json=base|{'kind':'entity','definition':{'description':'缺少身份'}}).status_code==400


def test_action_requires_explicit_preconditions_and_typed_inputs_outputs(client):
    approved(client,'biz:order')
    body={'semantic_id':'biz:incomplete_action','kind':'action','name':'追溯退款',
        'definition':{'description':'查找退款及原支付','subject':'biz:order','preconditions':['退款实例权限已授权'],
            'inputs':{},'outputs':{'path':'string'},'execution_level':'plan_only'},'evidence_ids':[evidence(client)]}
    response=client.post(ROOT+'/revisions',json=body)
    assert response.status_code==400 and '输入和输出各至少需要一个字段名及类型' in response.text
    complete=body|{'definition':body['definition']|{'inputs':{'refund_id':'string'}}}
    assert client.post(ROOT+'/revisions',json=complete).status_code==200


def test_reader_cannot_read_unapproved_assertion_or_its_pending_quotes(client):
    draft=client.post(ROOT+'/revisions',json={'semantic_id':'biz:private_draft','kind':'entity','name':'待审对象',
        'definition':{'description':'待审定义','identity':['tenant_id','id']},'evidence_ids':[evidence(client)]}).json()
    from kgsp.kb.service import Knowledge
    from kgsp.kb.worker import execute
    source=client.post('/api/uploads?filename=pending-object.md',content='未发布资料中的对象定义'.encode()).json()['id']
    knowledge=Knowledge(client.app.state.store)
    while job:=knowledge.claim(source_id=source):execute(knowledge,job)
    doc=next(d for d in client.get('/api/knowledge').json()['items'] if d['source_id']==source)
    block=client.get('/api/knowledge/'+doc['id']+'/versions/'+doc['latest_revision']).json()['blocks'][0]
    pending=client.post(ROOT+'/revisions',json={'semantic_id':'biz:approved_pending_source','kind':'entity','name':'原件仍待审对象',
        'definition':{'description':'原件仍待发布','identity':['id']},'evidence_ids':[block['id']]}).json()
    client.post(ROOT+'/revisions/'+pending['id']+'/approve',json={'expected_hash':pending['content_hash'],'reason':'本体审核不替代原件发布'})
    assert client.post('/api/users',json={'username':'assertion-reader','password':'reader-test-password','role':'reader','groups':['team']}).status_code==200
    client.post('/api/logout');client.post('/api/login',json={'username':'assertion-reader','password':'reader-test-password'})
    assert client.get(ROOT+'/revisions/'+draft['id']).status_code==404
    assert client.get(ROOT+'/revisions/'+pending['id']).status_code==404
    assert draft['id'] not in {r['id'] for r in client.get(ROOT+'/revisions').json()['items']}


@pytest.mark.parametrize('kind,definition',[
    ('entity',{'description':'对象','identity':[{}]}),
    ('property',{'subject':'biz:order','field':'order_amt','data_type':'decimal','nullable':'true'}),
    ('lifecycle',{'subject':'biz:order','states':['已支付'],'transitions':[{'from':'待支付','to':'已支付','event':'支付成功'}]}),
    ('action',{'subject':'biz:order','preconditions':True,'inputs':'任意','outputs':[],'execution_level':'plan_only'}),
])
def test_malformed_business_contracts_never_enter_review(client,kind,definition):
    approved(client,'biz:order')
    response=client.post(ROOT+'/revisions',json={'semantic_id':'biz:invalid','kind':kind,'name':'无效契约',
        'definition':definition,'evidence_ids':[evidence(client)]})
    assert response.status_code==400,response.text


def test_published_snapshot_answers_with_its_composite_identity(client):
    fields=['tenant_id','order_sku_id','dt']
    approved(client,'biz:tob_snapshot',definition={
        'description':'商城订单商品日快照','identity':fields})
    release=activated(client)
    response=client.post('/api/semantic/v1/ask',json={'question':'biz:tob_snapshot 的身份是什么'})
    assert response.status_code==200,response.text
    answer=response.json()
    fact=next(f for f in answer['facts'] if f['record_id']=='biz:tob_snapshot')
    assert 'tenant_id + order_sku_id + dt' in fact['text']
    assert answer['release_id']==release['id'] and answer['query_executed'] is False


def test_live_catalog_rejects_version_change_during_read(client, monkeypatch):
    release=activated(client)
    registry=client.app.state.semantic
    visible=registry.visible_records
    def change_generation(payload,actor):
        result=visible(payload,actor)
        with registry.store.transaction() as db:
            db.execute('UPDATE kp_semantic_active SET generation=generation+1 WHERE singleton=1')
        return result
    monkeypatch.setattr(registry,'visible_records',change_generation)
    result=client.get('/api/semantic/v1/ontology/live-revisions')
    assert result.status_code==409,result.text
    assert release['id'] not in result.text


def test_live_catalog_fails_closed_if_registered_source_policy_changes(client, monkeypatch):
    activated(client)
    registry=client.app.state.semantic
    original=registry.store.rows
    scans=0
    def changed(sql,params=()):
        nonlocal scans
        if sql.startswith('SELECT id,kind,root,enabled,groups_json FROM sources'):
            scans+=1
            if scans==2:
                with registry.store.transaction() as db:
                    db.execute('UPDATE sources SET enabled=0 WHERE id=(SELECT id FROM sources LIMIT 1)')
        return original(sql,params)
    monkeypatch.setattr(registry.store,'rows',changed)
    result=client.get('/api/semantic/v1/ontology/live-revisions')
    assert result.status_code==409 and scans==2
    assert 'items' not in result.json()


def test_live_catalog_omits_revoked_entity_without_switching_release(client):
    entity=approved(client,'biz:catalog_permission_test')
    release=activated(client)
    endpoint='/api/semantic/v1/ontology/live-revisions'
    before=client.get(endpoint).json()
    assert entity['id'] in {r['revision_id'] for r in before['items']}
    source_id=entity['evidence'][0]['source_id']
    disabled=client.patch('/api/sources/'+source_id,json={'enabled':False,'groups':['team']})
    assert disabled.status_code==200,disabled.text
    after=client.get(endpoint)
    assert after.status_code==200,after.text
    snapshot=after.json()
    assert snapshot['active_release']==release['id'] and snapshot['generation']==before['generation']
    assert entity['id'] not in {r['revision_id'] for r in snapshot['items']}
