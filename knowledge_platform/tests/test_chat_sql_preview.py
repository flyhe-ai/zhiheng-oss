from test_semantic_services import client, remote, activated


def test_sql_preview_followup_and_date_completion(client):
    activated(client)
    first=client.post('/api/semantic/v1/ask',json={'question':'GMV怎么计算'}).json()
    draft=client.post('/api/chat/sql-preview',json={'question':'生成sql','previous_id':first['id']})
    assert draft.status_code==200,draft.text
    value=draft.json()
    assert value['status']=='needs_clarification' and value['id'] and value['citations']
    assert ':start' in value['sql_preview']['queries'][0]['sql']
    assert ':partition' in value['sql_preview']['queries'][0]['sql']
    complete=client.post('/api/chat/sql-preview',json={'question':'业务日2026-11-10，快照2026-11-11','previous_id':value['id']})
    assert complete.status_code==200,complete.text
    result=complete.json()
    assert result['status']=='ready' and '2026-11-10' in result['sql_preview']['queries'][0]['sql']
    assert result['query_executed'] is False


def test_sql_preview_blocks_ambiguous_and_invalid_requests(client):
    activated(client)
    first=client.post('/api/semantic/v1/ask',json={'question':'GMV怎么计算'}).json()
    for question in ['生成净GMV sql','按城市生成sql','只看北京生成sql','业务日2026-02-30，快照2026-11-11']:
        result=client.post('/api/chat/sql-preview',json={'question':question,'previous_id':first['id']})
        assert result.status_code==200,result.text
        assert not result.json()['sql_preview']['queries'],question
    result=client.post('/api/chat/sql-preview',json={'question':'生成sql'})
    assert result.status_code==200 and not result.json()['sql_preview']['queries']


def test_sql_preview_session_turn_is_persisted_and_can_be_reloaded(client):
    activated(client)
    first=client.post('/api/chat/business-answer',json={'question':'电商 GMV 怎么算？','conversation_id':'business-conversation-1','request_id':'first-request-001'}).json()
    before=client.get('/api/chat/history')
    body={'question':'生成sql','previous_id':first['id'],'conversation_id':'business-conversation-1','request_id':'sql-request-001'}
    draft=client.post('/api/chat/sql-preview',json=body)
    assert draft.status_code==200,draft.text
    response=draft.json()
    assert response['sql_preview']['queries'][0]['metric_id']=='ec_gmv'
    assert 'dws_ec.dws_trade_order_detail' in response['sql_preview']['queries'][0]['sql']
    history=client.get('/api/chat/history').json()
    assert history['conversation_id']=='business-conversation-1'
    assert [m['question'] for m in history['messages']]==['电商 GMV 怎么算？','生成sql']
    assert history['messages'][-1]['response']['sql_preview']['queries'][0]['sql']==response['sql_preview']['queries'][0]['sql']
    assert 'no-store' in before.headers['cache-control']
    assert client.app.state.store.one('SELECT COUNT(*) AS count FROM kp_metric_runs')['count']==0


def test_business_answer_turn_is_idempotent_and_persisted(client):
    activated(client)
    body={'question':'GMV怎么计算','previous_id':None,'conversation_id':'business-conversation-2','request_id':'business-request-001'}
    first=client.post('/api/chat/business-answer',json=body)
    assert first.status_code==200,first.text
    replay=client.post('/api/chat/business-answer',json=body)
    assert replay.status_code==200,replay.text
    history=client.get('/api/chat/history').json()
    assert len(history['messages'])==1
    assert history['messages'][0]['response']['id']==first.json()['id']
    assert client.app.state.store.one('SELECT COUNT(*) AS count FROM kp_metric_runs')['count']==0


def test_draft_cites_only_the_compiled_metric_and_preserves_partial_dates(client):
    activated(client)
    value=client.post('/api/chat/sql-preview',json={'question':'给我生成 2026-11-10 的电商 GMV SQL'}).json()
    q=value['sql_preview']['queries'][0]
    assert "order_time >= '2026-11-10'" in q['sql'] and "order_time < '2026-11-11'" in q['sql'] and 'data_dt = :partition' in q['sql']
    assert {r['record_id'] for r in value['citations']}=={'ec_gmv'}
    assert not value['query_executed']
