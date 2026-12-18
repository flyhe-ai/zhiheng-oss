"""Draft, approval, projection and revocation for a source-declared ecommerce entity."""
from test_semantic_services import client, remote, activated
from test_governed_models import ROOT
from test_dual_entity_release import post

API='/api/semantic/v1'


def test_server_bound_reference_projection(client):
    activated(client)
    url=ROOT+'/reference-entities/ec_user/draft'
    item=post(client,url,{})
    assert item['state']=='draft' and item['semantic_id']=='biz:ec_user'
    assert post(client,url,{})['id']==item['id']
    definition=item['definition']
    model=client.get('/api/ontology/model').json()
    ref=next(v for v in model['fine_catalog'] if v['id']=='ec_user')
    assert definition['reference_asset_id']==ref['id']
    assert definition['reference_model_hash']==model['content_hash']
    assert definition['physical_mapping']==ref['physical'] and definition['identity']==['user_id']
    ev=item['evidence'][0]
    assert ev['source_type']=='catalog_entity' and ev['locator']=='entities.ec_user'
    assert 'ec_order' not in ev['quote'] and 'object_id' not in ev
    forged=dict(kind='entity',name='伪造',semantic_id='biz:ec_other',definition=definition,evidence_ids=[ev['evidence_id']])
    assert client.post(ROOT+'/revisions',json=forged).status_code==422
    for bad in ('ec_order','ec_nonexistent','ec_gmv','finance_order'):
        assert client.post(ROOT+'/reference-entities/'+bad+'/draft').status_code in (404,409)
    post(client,ROOT+'/revisions/'+item['id']+'/approve',{'expected_hash':item['content_hash'],'reason':'核对电商用户来源身份与证据'})
    args={'revision_id':item['id'],'operation':'online','expected_generation':1,'reason':'隔离测试只上线电商用户'}
    target=post(client,API+'/releases/prepare-item',args)
    release=API+'/releases/'+target['id']
    proof={'expected_hash':target['content_hash'],'reason':args['reason']}
    post(client,release+'/approve',proof)
    post(client,release+'/project',proof)
    post(client,release+'/activate-item',args|proof)
    row=next(v for v in client.get(ROOT+'/live-revisions').json()['items'] if v['revision_id']==item['id'])
    assert row['reference_asset_id']=='ec_user' and row['reference_model_hash']==model['content_hash']
    # A source policy added AFTER publication applies immediately, including to
    # cached card projections. No source document needs to be indexed for this check.
    store=client.app.state.store
    path=client.app.state.semantic.ec.root / ev['path']
    from kgsp.kb.service import Knowledge
    actor='reviewer'
    policy=Knowledge(store).add_source('隔离来源策略','file',str(path),['restricted'],actor)
    with store.transaction() as db:
        db.execute('UPDATE sources SET enabled=0 WHERE id=?',(policy,))
    assert client.get(ROOT+'/revisions/'+item['id']).status_code in (403,404,409)
    assert item['id'] not in str(client.get(ROOT+'/live-revisions').json())
    assert client.post(url).status_code in (403,404,409)


def test_non_reviewer_reference_draft_denied(client):
    assert client.post('/api/users',json={'username':'catalog-reader','password':'catalog-reader-test','role':'reader','groups':['team']}).status_code==200
    client.post('/api/logout')
    client.post('/api/login',json={'username':'catalog-reader','password':'catalog-reader-test'})
    assert client.post(ROOT+'/reference-entities/ec_user/draft').status_code==403


def test_catalog_binding_fails_on_content_drift_and_policy_relocation(client, tmp_path):
    import shutil
    from kgsp.reference_entities import SOURCES
    from kgsp.ontology import MODEL
    from kgsp.kb.service import Knowledge
    refs=client.app.state.governed_models.reference_entities
    root=tmp_path/'reference-tree'
    for relative in [MODEL, *SOURCES.values()]:
        target=root/relative
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(refs.root/relative,target)
    refs.root=root
    original=root/SOURCES['entities']
    store=client.app.state.store
    source=Knowledge(store).add_source('临时来源映射','file',str(original),['team'],'reviewer')
    url=ROOT+'/reference-entities/ec_user/draft'
    item=post(client,url,{})
    get=ROOT+'/revisions/'+item['id']
    assert client.get(get).status_code==200
    with store.transaction() as db:
        db.execute('UPDATE sources SET root=? WHERE id=?',(str(root/'another.yaml'),source))
    assert client.get(get).status_code==409
    with store.transaction() as db:
        db.execute('UPDATE sources SET root=? WHERE id=?',(str(original),source))
    assert client.get(get).status_code==200
    with original.open('a') as f:f.write('\n# a newly edited authority file\n')
    assert client.get(get).status_code==409
    assert post(client,url,{})['id']!=item['id']
    alternate='semantic_layer/shared/alias.yaml'
    shutil.copyfile(original,root/alternate)
    model=root/MODEL
    model.write_text(model.read_text().replace(SOURCES['entities'],alternate))
    assert client.post(url).status_code==409
    model.write_text(model.read_text().replace(alternate,SOURCES['entities']))
    original.write_text(original.read_text().replace('dim_ec.dim_df_user_base_info','dim_finance.private_customers'))
    assert client.post(url).status_code==409


def test_full_activation_rechecks_publisher_after_projection(client, monkeypatch):
    from test_dual_entity_release import API, projected_release
    version = projected_release(client, '测试整版投影期间撤去审核角色')
    service = client.app.state.semantic
    verify = service.projector.verify
    def change_role(payload, projection):
        verify(payload, projection)
        with service.store.transaction() as db:
            db.execute("UPDATE users SET role='reader' WHERE username='reviewer'")
    monkeypatch.setattr(service.projector, 'verify', change_role)
    response = client.post(API+'/releases/'+version['id']+'/activate', json={
        'expected_hash':version['content_hash'],'reason':'核对激活事务内重新授权','expected_generation':0})
    assert response.status_code == 403, response.text
    assert service.store.one('SELECT generation FROM kp_semantic_active WHERE singleton=1')['generation'] == 0
