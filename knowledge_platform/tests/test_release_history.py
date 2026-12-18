from test_dual_entity_release import API, DEMOPAY, post, projected_release, review_entity, switch
from test_semantic_services import client, remote
from kgsp.kb.service import audit


def test_history_tracks_each_activation_and_redacts_revoked_sources(client):
    history = API+'/release-history'
    assert client.get(history).json() == {'items': [], 'next_before': None}
    base = projected_release(client, '验证操作记录的基线版本')
    switch(client, base, 0)
    entity = review_entity(client, DEMOPAY, '测试治理对象', 'dwd_ec.test', ['id'])
    for gen, operation in enumerate(['online','offline','online'],1):
        scope = dict(revision_id=entity['id'],operation=operation,expected_generation=gen,reason='验证逐条上线下线的记录')
        target = post(client, API+'/releases/prepare-entity', scope)
        url = API+'/releases/'+target['id']
        decision = {'expected_hash':target['content_hash'],'reason':scope['reason']}
        if target['state'] == 'draft':
            post(client,url+'/approve',decision)
            post(client,url+'/project',decision)
        post(client,url+'/activate-entity',scope|decision)
    first = client.get(history,params={'limit':2}).json()
    second = client.get(history,params={'limit':2,'before':first['next_before']}).json()
    events = first['items']+second['items']
    assert second['next_before'] is None
    assert [e['generation'] for e in events] == [4,3,2,1]
    assert [e['operation'] for e in events] == ['online','offline','online','release']
    assert events[0]['release_id'] == events[2]['release_id']
    assert events[0]['id'] != events[2]['id']
    assert all(e['name']=='测试治理对象' and e['revision_id']==entity['id'] for e in events[:3])

    # Incomplete old receipts and unavailable evidence never yield an inferred object.
    store = client.app.state.store
    with store.transaction() as db:
        audit(db,'admin','semantic.activated',base['id'],{'reason':'内部备注请勿展示'})
        db.execute('UPDATE sources SET enabled=0 WHERE id=?',(entity['evidence'][0]['source_id'],))
    redacted = client.get(history)
    assert redacted.status_code==200
    assert entity['id'] not in redacted.text and DEMOPAY not in redacted.text
    assert '测试治理对象' not in redacted.text and '内部备注' not in redacted.text
    assert [e['operation'] for e in redacted.json()['items']] == ['unknown']*4+['release']
    client.cookies.clear()
    assert client.get(history).status_code==401


def test_history_discards_partial_page_after_source_group_revocation(client,monkeypatch):
    revision = review_entity(client,DEMOPAY,'受限交易定义','test.restricted',['id'])
    registry = client.app.state.semantic
    store = registry.store
    history = API+'/release-history'
    with store.transaction() as db:
        db.execute("UPDATE users SET role='reviewer', groups_json=? WHERE username='reviewer'", ('["team","restricted"]',))
        db.execute('UPDATE sources SET groups_json=? WHERE id=?', ('["restricted"]',revision['evidence'][0]['source_id']))
        audit(db,'reviewer','semantic.activated','sem_test',{'generation':1,'previous':None,
              'operation':'online','semantic_id':DEMOPAY,'revision_id':revision['id']})

    assert client.get(history).json()['items'][0]['name']=='受限交易定义'
    check = registry._document_guard
    def check_then_revoke(refs,actor):
        check(refs,actor)
        with store.transaction() as db:
            db.execute("UPDATE users SET groups_json=? WHERE username='reviewer'", ('["team"]',))
    monkeypatch.setattr(registry,'_document_guard',check_then_revoke)
    response = client.get(history)
    assert response.status_code == 409
    assert '受限交易定义' not in response.text and revision['id'] not in response.text
    denied = client.get(history).json()['items'][0]
    assert denied['operation']=='unknown' and 'revision_id' not in denied
