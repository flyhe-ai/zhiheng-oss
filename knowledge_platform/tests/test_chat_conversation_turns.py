"""Public turn routes, a shared temporary SQLite database and a controlled Agent."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from kgsp.app import create_app
from kgsp.semantic_registry import digest
from test_harness_receipt import CONVERSATION, approved_run, frames, ok, pilot, restart_client
from test_semantic_services import activated, client, remote


def client_for(home, upstream):
    app = create_app(home, run_workers=False,
                     harness_config={'base_url': 'http://fixture.invalid', 'agent_id': 'saved-agent', 'api_key': 'fixture'},
                     harness_transport=httpx.MockTransport(upstream))
    return TestClient(app, headers={'Origin': 'http://testserver'})


def completed(response_id):
    event = {'type': 'response.completed', 'response': {'id': response_id, 'status': 'completed'}}
    return httpx.Response(200, text='data: ' + json.dumps(event) + '\n\n')


def test_two_logins_on_separate_app_instances_cannot_both_start_a_turn(tmp_path, monkeypatch):
    monkeypatch.delenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT', raising=False)
    entered, finish = Event(), Event()
    calls = []

    async def upstream(request):
        question = json.loads(request.content)['input']
        calls.append(question)
        if question == '第一轮占用会话':
            entered.set()
            assert await asyncio.to_thread(finish.wait, 15)
        return completed('private-' + str(len(calls)))

    credentials = {'username': 'owner', 'password': 'test-owner-password'}
    turn = {'conversation_id': 'shared-conversation', 'request_id': 'first-request', 'question': '第一轮占用会话'}
    second = {**turn, 'request_id': 'second-request', 'question': '第二个登录窗口'}
    with client_for(tmp_path, upstream) as first, client_for(tmp_path, upstream) as other:
        assert first.post('/api/setup', json=credentials).status_code == 200
        assert other.post('/api/login', json=credentials).status_code == 200
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(first.post, '/api/chat/turn', json=turn)
            try:
                assert entered.wait(10)
                conflict = other.post('/api/chat/turn', json=second)
                assert conflict.status_code == 409, conflict.text
                for endpoint in ('business-answer', 'sql-preview'):
                    assert other.post('/api/chat/' + endpoint, json=second).status_code == 409
                detail = other.get('/api/chat/conversations/' + turn['conversation_id']).json()
                assert detail['active_request_id'] == turn['request_id']
                assert calls == [turn['question']]
            finally:
                finish.set()
            assert '"type":"completed"' in pending.result(timeout=10).text
        assert '"type":"completed"' in other.post('/api/chat/turn', json=second).text
        assert calls == [turn['question'], second['question']]


def test_lost_agent_reply_is_not_dispatched_again_after_restart(tmp_path):
    calls = []

    def upstream(request):
        calls.append(json.loads(request.content))
        return completed('private-reply')

    body = {'conversation_id': 'restart-conversation', 'request_id': 'request-restart', 'question': 'GMV 的口径'}
    with client_for(tmp_path, upstream) as client:
        assert client.post('/api/setup', json={'username': 'owner', 'password': 'test-owner-password'}).is_success
        assert '"type":"completed"' in client.post('/api/chat/turn', json=body).text
        cookies = dict(client.cookies)
    with client_for(tmp_path, upstream) as restarted:
        restarted.cookies.update(cookies)
        result = restarted.post('/api/chat/turn', json=body)
        assert result.status_code == 409, result.text
        assert '未确认' in result.json()['detail']
        assert 'private-reply' not in result.text
        assert restarted.post('/api/chat/business-answer', json=body).status_code == 409
        assert len(calls) == 1


def test_reopened_version_blocks_old_turn_and_starts_a_fresh_agent_chain(tmp_path):
    calls = []

    def upstream(request):
        calls.append(json.loads(request.content))
        return completed('private-' + str(len(calls)))

    with client_for(tmp_path, upstream) as client:
        assert client.post('/api/setup', json={'username': 'owner', 'password': 'test-owner-password'}).is_success
        chat = client.post('/api/chat/conversations', json={'operation_id': 'create-conversation'}).json()
        conv = chat['conversation_id']
        path = '/api/chat/conversations/' + conv
        turn = {'conversation_id': conv, 'conversation_version': chat['version'],
                'request_id': 'first-request', 'question': 'GMV 怎么计算？'}
        assert '"type":"completed"' in client.post('/api/chat/turn', json=turn).text
        closed = client.post(path + '/close', json={'operation_id': 'close-conversation',
                                                    'expected_version': chat['version']}).json()
        for endpoint in ('turn', 'business-answer', 'sql-preview'):
            assert client.post('/api/chat/' + endpoint, json=turn).status_code == 409
        opened = client.post(path + '/reopen', json={'operation_id': 'reopen-conversation',
                                                     'expected_version': closed['version']}).json()
        current = {**turn, 'conversation_version': opened['version']}
        assert client.post('/api/chat/turn', json=current).status_code == 409
        assert client.post('/api/chat/turn', json={**turn, 'request_id': 'different-request'}).status_code == 409
        stop = '/api/chat/turn/first-request/cancel'
        assert client.post(stop, json={'conversation_id': conv, 'conversation_version': chat['version']}).status_code == 409
        assert client.post(stop, json={'conversation_id': conv, 'conversation_version': opened['version']}).status_code == 404
        assert '"type":"completed"' in client.post('/api/chat/turn', json={**current, 'request_id': 'new-request'}).text
        assert ['previous_response_id' in call for call in calls] == [False, False]
        assert client.get(path).json()['active_request_id'] is None


def test_stop_on_another_worker_requires_the_originating_login_and_version(tmp_path):
    entered, finish = Event(), Event()

    async def upstream(request):
        entered.set()
        while not finish.is_set():
            await asyncio.sleep(0.02)
        return completed('private-late')

    credentials = {'username': 'owner', 'password': 'test-owner-password'}
    with client_for(tmp_path, upstream) as first, client_for(tmp_path, upstream) as other:
        assert first.post('/api/setup', json=credentials).is_success
        chat = first.post('/api/chat/conversations', json={'operation_id': 'create-conversation'}).json()
        target = {'conversation_id': chat['conversation_id'], 'conversation_version': chat['version']}
        stop = '/api/chat/turn/remote-request/cancel'
        assert other.post('/api/login', json=credentials).is_success
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(first.post, '/api/chat/turn', json={**target, 'question': '取消这轮', 'request_id': 'remote-request'})
            try:
                assert entered.wait(8)
                assert other.post(stop, json=target).status_code == 404
                other.cookies.clear()
                other.cookies.update(first.cookies)
                assert other.post(stop, json={**target, 'conversation_version': chat['version'] + 1}).status_code == 409
                response = other.post(stop, json=target)
                assert response.status_code == 200, response.text
                assert response.json() == {'state': 'cancellation_requested'}
                events = [json.loads(s[6:]) for s in pending.result(timeout=5).text.splitlines() if s.startswith('data: ')]
                assert [e['type'] for e in events] == ['start', 'cancelled']
            finally:
                finish.set()
        assert other.get('/api/chat/conversations/' + target['conversation_id']).json()['active_request_id'] is None


def test_reopen_preserves_verified_receipt_without_reusing_old_provider_chain(pilot):
    source = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    run = approved_run(pilot, source)
    assert pilot.client.app.state.metric_queries.step(run['id'])
    path = '/api/chat/conversations/' + CONVERSATION
    closed = ok(pilot.client.post(path + '/close', json={'operation_id': 'close-receipt', 'expected_version': 1}))
    opened = ok(pilot.client.post(path + '/reopen', json={'operation_id': 'reopen-receipt', 'expected_version': closed['version']}))
    assert ok(pilot.client.get(path))['messages'][0]['run']['id'] == run['id']
    response = pilot.turn('解释这份查询回执', 'explain-old-receipt', source_request_id='source-request-001',
                          receipt_run_id=run['id'], conversation_version=opened['version'])
    assert response.status_code == 409, response.text
    assert len(pilot.calls) == len(pilot.warehouse_calls) == 1


def test_legacy_local_answer_recovers_only_with_the_original_parent_and_route(client):
    activated(client)
    chat = ok(client.post('/api/chat/conversations', json={'operation_id': 'create-local-chat'}))
    context = {'conversation_id': chat['conversation_id'], 'conversation_version': chat['version']}
    business = '/api/chat/business-answer'
    parents = [ok(client.post(business, json={**context, 'request_id': req, 'question': 'GMV 怎么计算'}))['id']
               for req in ('first-parent', 'other-parent')]
    turn = {**context, 'request_id': 'legacy-local-request', 'question': '来源是哪张表？', 'previous_id': parents[0]}
    # Pre-migration state after the semantic answer committed but before its
    # history append or HTTP response. Both parent questions have identical text.
    semantic_key = digest([context['conversation_id'], turn['request_id'], 'business'])
    old = ok(client.post('/api/semantic/v1/ask', json={
        'question': turn['question'], 'previous_id': parents[0], 'idempotency_key': semantic_key,
    }))
    assert client.post('/api/chat/sql-preview', json=turn).status_code == 409
    assert client.post(business, json={**turn, 'previous_id': parents[1]}).status_code == 409
    for _ in range(2):
        assert ok(client.post(business, json=turn))['id'] == old['id']
    detail = ok(client.get('/api/chat/conversations/' + context['conversation_id']))
    assert [m['response']['id'] for m in detail['messages']] == [*parents, old['id']]


def test_restart_replays_verified_pilot_answer_for_originating_login(pilot):
    question = 'GMV 怎么计算？'
    before = frames(pilot.turn(question))
    assert before[-1]['grounding']['facts']
    with restart_client(pilot) as restarted:
        pilot.client = restarted
        assert frames(pilot.turn(question, conversation_version=1)) == before
        assert pilot.turn('换一个问题', conversation_version=1).status_code == 409
        assert ok(restarted.get('/api/chat/conversations/' + CONVERSATION))['active_request_id'] is None
    assert len(pilot.calls) == 1


def test_concurrent_completed_receipt_reads_never_claim_an_active_turn(pilot, monkeypatch):
    source = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    run = approved_run(pilot, source)
    assert pilot.client.app.state.metric_queries.step(run['id'])
    body = {'question': '解释这个回执', 'conversation_id': CONVERSATION, 'conversation_version': 1,
            'request_id': 'explain-this-receipt', 'receipt_run_id': run['id'], 'source_request_id': 'source-request-001'}
    path = '/api/chat/turn'
    expected = frames(pilot.client.post(path, json=body))
    assert expected[-1]['type'] == 'completed'
    entered, finish = Event(), Event()
    gateway = pilot.client.app.state.harness_gateway
    replay = gateway.replay

    async def slow_reader(events):
        entered.set()
        while not finish.is_set():
            await asyncio.sleep(0.01)
        async for frame in replay(events):
            yield frame

    monkeypatch.setattr(gateway, 'replay', slow_reader)
    with restart_client(pilot) as other, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(pilot.client.post, path, json=body)
        try:
            assert entered.wait(8)
            assert frames(other.post(path, json=body)) == expected
            detail = ok(other.get('/api/chat/conversations/' + CONVERSATION))
            assert detail['active_request_id'] is None
            assert other.post(path, json={**body, 'conversation_version': 2}).status_code == 409
            assert other.post(path, json={**body, 'source_request_id': 'different-source'}).status_code == 409
        finally:
            finish.set()
        assert frames(first.result(timeout=8)) == expected
        history = pilot.client.app.state.chat_history
        store = pilot.client.app.state.store
        owner = store.one("SELECT id FROM users WHERE username='owner'")['id']
        history.claim_turn(owner, CONVERSATION, 'genuinely-active-request', 1)
        try:
            assert other.post(path, json=body).status_code == 409
        finally:
            history.release_turn(owner, CONVERSATION, 'genuinely-active-request')
        source_key = (owner, CONVERSATION, body['source_request_id'])
        with store.transaction() as db:
            original = db.execute('''SELECT harness_upstream_id FROM kp_chat_history_turns
                WHERE actor_id=? AND conversation_id=? AND request_id=?''', source_key).fetchone()[0]
            db.execute('''UPDATE kp_chat_history_turns SET harness_upstream_id='changed-source'
                WHERE actor_id=? AND conversation_id=? AND request_id=?''', source_key)
        assert other.post(path, json=body).status_code == 409
        with store.transaction() as db:
            db.execute('''UPDATE kp_chat_history_turns SET harness_upstream_id=?
                WHERE actor_id=? AND conversation_id=? AND request_id=?''', (original, *source_key))
            db.execute("UPDATE kp_metric_runs SET state='failed' WHERE id=?", (run['id'],))
        assert other.post(path, json=body).status_code == 409
    assert len(pilot.calls) == 2 and len(pilot.warehouse_calls) == 1


@pytest.mark.parametrize('terminal,code,error', [
    ('error', 'upstream_rate_limited', '后台 Agent 当前请求已满，请稍后再试。'),
    ('error', 'upstream_incomplete', '后台 Agent 连接中断，本轮未完成。'),
    ('cancelled', None, '本轮问答已取消。'),
])
def test_unfinished_pilot_turn_survives_refresh_restart_and_reopen(tmp_path, monkeypatch, terminal, code, error):
    entered, finish = Event(), Event()
    calls = []

    async def upstream(request):
        calls.append(request.url.path)
        if code == 'upstream_rate_limited':
            return httpx.Response(429, text='private upstream diagnostic')
        if code == 'upstream_incomplete':
            return httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"private upstream diagnostic"}\n\ndata: [DONE]\n\n')
        entered.set()
        while not finish.is_set():
            await asyncio.sleep(0.02)
        return completed('private-late')

    monkeypatch.setenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT', '1')
    with client_for(tmp_path, upstream) as first:
        ok(first.post('/api/setup', json={'username': 'owner', 'password': 'test-owner-password'}))
        token = ok(first.post('/api/semantic/v1/access-tokens', json={'name': 'fixture', 'days': 1}))
        monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_TOKEN_ID', token['id'])
        chat = ok(first.post('/api/chat/conversations', json={'operation_id': 'create-refresh-chat'}))
        target = {'conversation_id': chat['conversation_id'], 'conversation_version': chat['version']}
        turn = {**target, 'request_id': 'unfinished-request', 'question': '查询 GMV 口径'}
        path = '/api/chat/conversations/' + target['conversation_id']
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(first.post, '/api/chat/turn', json=turn)
            try:
                if terminal == 'cancelled':
                    assert entered.wait(8)
                    ok(first.post('/api/chat/turn/unfinished-request/cancel', json=target))
                events = frames(pending.result(timeout=8))
            finally:
                finish.set()
        assert (events[-1]['type'], events[-1].get('code')) == (terminal, code)
        assert frames(first.post('/api/chat/turn', json=turn)) == events
        cookies = dict(first.cookies)
        expected = [{'id': turn['request_id'], 'question': turn['question'], 'error': error}]
        detail = ok(first.get(path))
        assert (detail['messages'], detail['active_request_id'], detail['interrupted_request_id']) == (expected, None, None)
        assert 'private upstream diagnostic' not in first.get('/api/chat/history').text
        stored = first.app.state.store.one('''SELECT question,failure_code,verified_question,answer_id,
            harness_upstream_id,harness_suggestion FROM kp_chat_history_turns WHERE conversation_id=? AND request_id=?''',
            (target['conversation_id'], turn['request_id']))
        assert stored == dict(question=turn['question'], failure_code=code or 'cancelled', verified_question='',
                              answer_id='', harness_upstream_id=None, harness_suggestion=None)
    with client_for(tmp_path, upstream) as restarted:
        restarted.cookies.update(cookies)
        assert ok(restarted.get(path))['messages'] == expected
        sibling = ok(restarted.post('/api/chat/conversations', json={'operation_id':'create-sibling'}))
        assert ok(restarted.get('/api/chat/conversations/' + sibling['conversation_id']))['messages'] == []
        assert frames(restarted.post('/api/chat/turn', json=turn)) == events
        assert restarted.post('/api/chat/turn', json={**turn, 'question': '换个问题'}).status_code == 409
        with TestClient(restarted.app, headers={'Origin': 'http://testserver'}) as other_login:
            ok(other_login.post('/api/login', json={'username':'owner','password':'test-owner-password'}))
            assert ok(other_login.get(path))['messages'] == []
            assert other_login.post('/api/chat/turn', json=turn).status_code == 409
        closed = ok(restarted.post(path + '/close', json={'operation_id': 'close-failed', 'expected_version': 1}))
        assert ok(restarted.get(path))['messages'] == expected
        reopened = ok(restarted.post(path + '/reopen', json={'operation_id': 'reopen-failed', 'expected_version': closed['version']}))
        assert ok(restarted.get(path))['messages'] == expected
        for version in (1, reopened['version']):
            assert restarted.post('/api/chat/turn', json={**turn, 'conversation_version': version}).status_code == 409
    assert calls == ['/api/agents/v1/responses']


def test_failed_followup_keeps_its_original_question_and_never_becomes_context(pilot, monkeypatch):
    original = 'GMV 怎么计算？'
    first = frames(pilot.turn(original, 'grounded-first'))[-1]['grounding']
    assert first['facts']
    failed = '来自哪张表？'
    failed_inputs = []

    async def drop(request):
        failed_inputs.append(json.loads(request.content)['input'])
        raise httpx.RemoteProtocolError('private transport diagnostic', request=request)

    with monkeypatch.context() as patch:
        patch.setattr(pilot.client.app.state.harness_gateway.transport, 'handler', drop)
        event = frames(pilot.turn(failed, 'dropped-followup'))[-1]
        assert event['code'] == 'upstream_incomplete'
    assert original in failed_inputs[0] and failed in failed_inputs[0]
    with restart_client(pilot) as restarted:
        pilot.client = restarted
        next_question = '依据是什么？'
        assert frames(pilot.turn(next_question, 'grounded-followup'))[-1]['type'] == 'completed'
        payload = pilot.calls[-1]
        assert original in payload['input'] and failed not in payload['input'] and 'previous_response_id' not in payload
        detail = ok(restarted.get('/api/chat/conversations/' + CONVERSATION))
        assert [m['question'] for m in detail['messages']] == [original, failed, next_question]
        assert detail['messages'][0]['response']['id'] == first['id']
        assert detail['messages'][1] == {'id':'dropped-followup', 'question':failed, 'error':event['message']}
        assert 'private transport diagnostic' not in str(detail)


def test_browser_disconnect_is_not_recorded_as_an_explicit_stop(tmp_path, monkeypatch):
    entered, finish = Event(), Event()
    calls = []

    async def upstream(request):
        calls.append(request.url.path)
        entered.set()
        while not finish.is_set():
            await asyncio.sleep(0.02)
        return completed('private-late')

    monkeypatch.setenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT', '1')
    with client_for(tmp_path, upstream) as first:
        ok(first.post('/api/setup', json={'username':'owner','password':'test-owner-password'}))
        token = ok(first.post('/api/semantic/v1/access-tokens', json={'name':'fixture','days':1}))
        monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_TOKEN_ID', token['id'])
        body = {'conversation_id':'disconnected-chat','request_id':'disconnected-request','question':'GMV 怎么算？'}
        cookies = dict(first.cookies)
        try:
            with first.stream('POST', '/api/chat/turn', json=body) as response:
                assert response.status_code == 200 and entered.wait(8)
                response.close()
        finally:
            finish.set()
    with client_for(tmp_path, upstream) as restarted:
        restarted.cookies.update(cookies)
        detail = ok(restarted.get('/api/chat/conversations/' + body['conversation_id']))
        assert detail['messages'] == [{'id':body['request_id'], 'question':body['question'], 'error':'问答连接已中断，本轮未完成。'}]
        assert frames(restarted.post('/api/chat/turn', json=body))[-1]['code'] == 'client_disconnected'
    assert calls == ['/api/agents/v1/responses']
