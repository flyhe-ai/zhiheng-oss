"""Public HTTP P3 tests with local semantic receipts and mocked outbound services."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from kgsp.app import create_app
from kgsp.semantic_projection import SemanticProjector
from kgsp.store import initialize
from test_semantic_services import activated, remote
from test_chat_acceptance_ui import SyntheticWarehouse


CONVERSATION = 'conversation-p3'
METRICS = '/api/semantic/v1/metrics'


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def frames(response):
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


class Pilot:
    def __init__(self, home, remote):
        self.home = home
        self.remote = remote
        self.calls = []
        self.mcp_answers = []
        self.warehouse_calls = []
        self.choice = ['sources', 'result']
        self.receipt_failure = None
        self.upstream_hook = None

    def app(self):
        pilot = self

        class Warehouse(SyntheticWarehouse):
            def execute_governed(self, sql, tables, cancelled):
                pilot.warehouse_calls.append(sql)
                return super().execute_governed(sql, tables, cancelled)

        return create_app(
            self.home, run_workers=False, warehouse=Warehouse(),
            semantic_projector=SemanticProjector(initialize(self.home), transport=self.remote[1]),
            harness_config={'base_url': 'http://agent.test', 'agent_id': 'saved-agent', 'api_key': 'mock-key'},
            harness_transport=httpx.MockTransport(self.upstream),
        )

    async def upstream(self, request):
        payload = json.loads(request.content)
        self.calls.append(payload)
        upstream_id = f'mock-remote-{len(self.calls)}'
        seen = []
        if payload['input'].startswith('{'):
            if self.upstream_hook:
                await self.upstream_hook()
            text = ('unverified 30.30-UNVERIFIED' if self.receipt_failure == 'invalid_json'
                    else json.dumps({'fact_ids': self.choice}))
            output = [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': text}]}]
            actual_call = {'type': 'function_call', 'call_id': 'c2', 'name': 'ask_mcp_zhiheng'}
            actual_output = {'type': 'function_call_output', 'call_id': 'c2', 'output': '30.30-UNVERIFIED'}
            if self.receipt_failure == 'tool_output':
                output.insert(0, actual_output)
            elif self.receipt_failure == 'tool_stream':
                seen.append({'type': 'response.output_item.added', 'item': actual_call})
        else:
            question = json.loads(payload['input'].split('当前问题：', 1)[1])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.client.app), base_url='http://testserver') as local:
                mcp = ok(await local.post('/mcp', headers={'Authorization': 'Bearer ' + self.token}, json={
                    'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                    'params': {'name': 'ask', 'arguments': {'question': question, 'limit': 1}},
                }))['result']
                assert mcp['isError'] is False
                answer = json.loads(mcp['content'][0]['text'])
                self.mcp_answers.append(answer)
            output = [
                {'type': 'function_call', 'name': 'ask_mcp_zhiheng', 'call_id': 'ask1',
                 'arguments': json.dumps({'question': question})},
                {'type': 'function_call_output', 'call_id': 'ask1', 'output': json.dumps(answer)},
            ]
        event = {'type': 'response.completed', 'response': {'id': upstream_id, 'status': 'completed', 'output': output}}
        return httpx.Response(200, text=''.join('data: ' + json.dumps(e) + '\n\n' for e in [*seen, event]))

    def turn(self, question, key='source-request-001', **extra):
        return self.client.post('/api/chat/turn', json={
            'conversation_id': CONVERSATION, 'request_id': key, 'question': question, **extra})


@pytest.fixture
def pilot(tmp_path, monkeypatch, remote):
    monkeypatch.setenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT', '1')
    monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_ASK_TOOL_NAME', 'ask_mcp_zhiheng')
    p = Pilot(tmp_path / 'pilot', remote)
    with TestClient(p.app(), headers={'Origin': 'http://testserver'}) as client:
        p.client = client
        ok(client.post('/api/setup', json={'username': 'owner', 'password': 'owner-test-password'}))
        token = ok(client.post('/api/semantic/v1/access-tokens', json={'name': 'pilot', 'days': 1}))
        p.token = token['token']
        p.token_id = token['id']
        monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_TOKEN_ID', p.token_id)
        activated(client)
        yield p


def test_verified_gmv_suggestion_preserves_missing_date_and_restores_history(pilot):
    terminal = frames(pilot.turn('2026-11-10 的 GMV 是多少'))[-1]
    assert terminal['type'] == 'completed'
    assert pilot.mcp_answers[0]['query_suggestion']['request']['metric_ids'] == []
    suggestion = terminal['grounding']['query_suggestion']
    assert suggestion['status'] == 'needs_clarification'
    assert suggestion['missing'] == ['partition']
    assert suggestion['request']['metric_ids'] == ['ec_gmv']
    assert suggestion['request']['start'] == suggestion['request']['end'] == '2026-11-10'
    assert suggestion['request']['partition'] is None
    history = ok(pilot.client.get('/api/chat/history'))
    assert history['messages'][0]['response']['query_suggestion'] == suggestion
    assert pilot.warehouse_calls == []


def test_snapshot_followup_uses_immediate_verified_gmv_and_does_not_cross_topics(pilot):
    frames(pilot.turn('2026-11-10 的 GMV 是多少'))
    second = frames(pilot.turn('快照 2026-11-11', 'source-request-002'))[-1]
    suggestion = second['grounding']['query_suggestion']
    assert suggestion['status'] == 'ready'
    assert suggestion['request'] == {
        'metric_ids': ['ec_gmv'], 'dimension_ids': [], 'start': '2026-11-10', 'end': '2026-11-10',
        'partition': '2026-11-11', 'release_id': second['grounding']['release_id'],
    }
    assert pilot.calls[-1]['previous_response_id'] == 'mock-remote-1'
    frames(pilot.turn('退款成功时间的口径是什么', 'source-request-003'))
    fourth = frames(pilot.turn('快照 2026-11-12', 'source-request-004'))[-1]
    assert not fourth['grounding'].get('query_suggestion')
    assert pilot.warehouse_calls == []


def approved_run(pilot, terminal, key='metric-request-001', *, source='source-request-001'):
    request = terminal['grounding']['query_suggestion']['request']
    plan = ok(pilot.client.post(METRICS + '/preview', json=request))
    assert pilot.warehouse_calls == []
    source_field = {'source_request_id': source} if source else {}
    approval = ok(pilot.client.post(METRICS + '/approvals', json={
        **request, 'conversation_id': CONVERSATION, 'plan_hash': plan['plan_hash'], **source_field,
    }))
    run = ok(pilot.client.post(METRICS + '/runs', json={
        **request, 'conversation_id': CONVERSATION, 'expected_plan_hash': plan['plan_hash'],
        'idempotency_key': key, 'approval_token': approval['approval_token'],
    }))
    return run


def receipt_turn(pilot, run, *, key=None, source='source-request-001', question='请根据本次 GMV 查询回执说明结果和口径。'):
    return pilot.turn(question, key or 'receipt-' + run['id'],
                      receipt_run_id=run['id'], source_request_id=source)


@pytest.mark.parametrize('change', ['pilot_disabled', 'token_revoked', 'source_changed'])
def test_worker_refuses_gmv_after_queued_approval_loses_authority(pilot, monkeypatch, change):
    source = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    run = approved_run(pilot, source)
    assert run['state'] == 'queued'
    app = pilot.client.app
    if change == 'pilot_disabled':
        monkeypatch.setenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT', '0')
    elif change == 'token_revoked':
        assert ok(pilot.client.delete('/api/semantic/v1/access-tokens/' + pilot.token_id))['revoked']
    else:
        # Leave the query suggestion and plan unchanged while invalidating its origin.
        with app.state.store.transaction() as db:
            db.execute('UPDATE kp_chat_history_turns SET harness_upstream_id=? WHERE request_id=?',
                       ('replaced-source-response', 'source-request-001'))

    assert app.state.metric_queries.step(run['id'])
    assert pilot.warehouse_calls == []
    receipt = ok(pilot.client.get(METRICS + '/runs/' + run['id']))
    assert receipt['state'] == 'failed' and receipt['result'] is None


def test_gmv_receipt_is_explained_once_from_verified_agent_selection(pilot):
    source = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    run = approved_run(pilot, source)
    queued = ok(pilot.client.get('/api/chat/history'))['messages'][0]
    assert queued['executionStarted'] is True and queued['run']['state'] == 'queued'
    assert queued['run']['plan']['plan_hash'] == run['plan']['plan_hash']
    assert receipt_turn(pilot, run).status_code == 409
    assert len(pilot.calls) == 1
    assert pilot.client.app.state.metric_queries.step(run['id'])
    verified_run = ok(pilot.client.get(METRICS + '/runs/' + run['id']))
    assert verified_run['state'] == 'succeeded'
    assert verified_run['result']['rows'][0]['metrics']['ec_gmv'] == '30.30'
    explanation = frames(receipt_turn(pilot, run))
    completed = explanation[-1]
    assert completed['type'] == 'completed'
    assert completed['grounding']['receipt_run_id'] == run['id']
    assert [f['id'] for f in completed['grounding']['facts']] == ['sources', 'result']
    assert completed['grounding']['citations']
    assert 'dws_ec.dws_trade_order_detail' in completed['answer']
    assert pilot.calls[-1]['previous_response_id'] == 'mock-remote-1'
    data = json.loads(pilot.calls[-1]['input'])['receipt']
    assert set(data) == {'data_state', 'row_count', 'field_refs', 'fact_labels'}
    assert data['row_count'] == 1
    assert all(s not in json.dumps(pilot.calls[-1]) for s in ('30.30', 'SELECT', '2026-11-11', run['id']))
    assert frames(receipt_turn(pilot, run)) == explanation
    restored = ok(pilot.client.get('/api/chat/history'))['messages'][0]
    assert restored['run'] == verified_run
    assert isinstance(restored['receiptSummary'], str)
    assert restored['receiptSummary'] == completed['answer']
    assert receipt_turn(pilot, run, key='receipt-incompatible-key').status_code == 409
    assert receipt_turn(pilot, run, question='这个值是什么').status_code == 409
    assert len(pilot.calls) == 2
    assert len(pilot.warehouse_calls) == 1


def test_pilot_never_silently_drops_extra_filters_and_resolves_relative_dates(pilot):
    filtered = frames(pilot.turn('仅已支付订单的 GMV 是多少，业务日2026-11-10，快照2026-11-11'))[-1]
    suggestion = filtered['grounding']['query_suggestion']
    assert suggestion['status'] == 'needs_evidence'
    assert 'unsupported_conditions' in suggestion['missing']
    plan = ok(pilot.client.post(METRICS + '/preview', json=suggestion['request']))
    denied = pilot.client.post(METRICS + '/approvals', json={
        **suggestion['request'], 'plan_hash': plan['plan_hash'], 'conversation_id': CONVERSATION,
        'source_request_id': 'source-request-001',
    })
    assert denied.status_code == 409
    followup_id = 'source-request-filtered-snapshot'
    followup = frames(pilot.turn('快照 2026-11-12', followup_id))[-1]['grounding']['query_suggestion']
    assert followup['status'] == 'needs_evidence'
    assert 'unsupported_conditions' in followup['missing']
    assert followup['request']['partition'] == '2026-11-12'
    assert followup['request']['start'] == followup['request']['end'] == '2026-11-10'
    followup_plan = ok(pilot.client.post(METRICS + '/preview', json=followup['request']))
    denied = pilot.client.post(METRICS + '/approvals', json={
        **followup['request'], 'plan_hash': followup_plan['plan_hash'], 'conversation_id': CONVERSATION,
        'source_request_id': followup_id,
    })
    assert denied.status_code == 409
    assert pilot.warehouse_calls == []
    relative = frames(pilot.turn('昨天的 GMV 是多少', 'source-request-002'))[-1]
    request = relative['grounding']['query_suggestion']['request']
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    assert request['start'] == request['end'] == (today - timedelta(days=1)).isoformat()
    assert relative['grounding']['query_suggestion']['missing'] == ['partition']
    snapshot = frames(pilot.turn('快照改为今天', 'source-request-003'))[-1]['grounding']['query_suggestion']
    assert snapshot['status'] == 'ready' and snapshot['request']['partition'] == today.isoformat()
    assert snapshot['request']['start'] == request['start']
    assert pilot.warehouse_calls == []


def restart_client(pilot):
    client = TestClient(pilot.app(), headers={'Origin': 'http://testserver'})
    client.cookies.update(pilot.client.cookies)
    return client


@pytest.mark.parametrize('failure', ['invalid_json', 'tool_output', 'tool_stream'])
def test_concurrent_and_failed_receipt_attempt_survives_new_app_instance(pilot, failure):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    terminal = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    run = approved_run(pilot, terminal)
    assert pilot.client.app.state.metric_queries.step(run['id'])
    entered, finish = Event(), Event()
    pilot.receipt_failure = failure

    async def wait_for_duplicate():
        entered.set()
        assert await asyncio.to_thread(finish.wait, 20)

    pilot.upstream_hook = wait_for_duplicate
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(receipt_turn, pilot, run)
        try:
            assert entered.wait(20)
            assert receipt_turn(pilot, run).status_code == 409
            assert receipt_turn(pilot, run, key='receipt-second-key').status_code == 409
        finally:
            finish.set()
        response = pending.result(timeout=20)
    assert frames(response)[-1]['code'] == 'invalid_receipt_agent_output'
    assert '30.30-UNVERIFIED' not in response.text

    with restart_client(pilot) as restarted:
        pilot.client = restarted
        assert receipt_turn(pilot, run).status_code == 409
        assert receipt_turn(pilot, run, key='receipt-third-key').status_code == 409
        assert ok(restarted.get(METRICS + '/runs/' + run['id']))['state'] == 'succeeded'
        restored = ok(restarted.get('/api/chat/history'))['messages'][0]
        assert restored['run']['id'] == run['id']
        assert restored['receiptError']
        assert 'receiptSummary' not in restored
    assert len(pilot.calls) == 2
    assert len(pilot.warehouse_calls) == 1


def test_approved_origin_is_exact_even_when_two_turns_have_identical_plans(pilot):
    first = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    second = frames(pilot.turn('查一下 GMV，业务日2026-11-10，快照 2026-11-11', 'source-request-002'))[-1]
    assert first['grounding']['query_suggestion']['request'] == second['grounding']['query_suggestion']['request']
    run = approved_run(pilot, first)
    assert pilot.client.app.state.metric_queries.step(run['id'])
    assert receipt_turn(pilot, run, source='source-request-002').status_code == 409
    assert len(pilot.calls) == 2
    assert frames(receipt_turn(pilot, run))[-1]['type'] == 'completed'
    assert pilot.calls[-1]['previous_response_id'] == 'mock-remote-1'
    assert frames(pilot.turn('来源是哪张表', 'source-request-003'))[-1]['type'] == 'completed'
    assert pilot.calls[-1]['previous_response_id'] == 'mock-remote-2'


def test_successful_receipt_replays_after_restart_only_for_original_login(pilot):
    terminal = frames(pilot.turn('2026-11-10 的 GMV 是多少，快照 2026-11-11'))[-1]
    run = approved_run(pilot, terminal)
    assert pilot.client.app.state.metric_queries.step(run['id'])
    first = frames(receipt_turn(pilot, run))
    assert first[-1]['type'] == 'completed'
    with restart_client(pilot) as restarted:
        pilot.client = restarted
        assert frames(receipt_turn(pilot, run)) == first
        summary = ok(restarted.get('/api/chat/history'))['messages'][0]['receiptSummary']
        assert isinstance(summary, str) and summary == first[-1]['answer']
        assert receipt_turn(pilot, run, key='receipt-new-key').status_code == 409
        with TestClient(restarted.app, headers={'Origin': 'http://testserver'}) as new_login:
            ok(new_login.post('/api/login', json={'username': 'owner', 'password': 'owner-test-password'}))
            pilot.client = new_login
            assert receipt_turn(pilot, run).status_code in {403, 409}
            restored = ok(new_login.get('/api/chat/history'))['messages'][0]
            assert 'run' not in restored and 'receiptSummary' not in restored
    assert len(pilot.calls) == 2
    assert len(pilot.warehouse_calls) == 1
