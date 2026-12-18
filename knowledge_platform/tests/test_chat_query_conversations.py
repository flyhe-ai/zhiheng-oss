"""Conversation-bound approvals and restored query receipts over the public HTTP API."""
from uuid import uuid4

from fastapi.testclient import TestClient

from test_harness_receipt import METRICS, frames, ok, pilot
from test_semantic_services import remote


QUESTION = '2026-11-10 的 GMV 是多少，快照 2026-11-11'
SOURCE = 'business-source-001'
CONVERSATIONS = '/api/chat/conversations'


def local_plan(client, conversation_id):
    answer = ok(client.post('/api/chat/business-answer', json={
        'conversation_id': conversation_id, 'request_id': SOURCE, 'question': QUESTION,
    }))
    suggestion = answer['query_suggestion']
    assert suggestion['status'] == 'ready'
    return ok(client.post(METRICS + '/preview', json=suggestion['request']))


def consent(client, chat, plan, **source):
    return client.post(METRICS + '/approvals', json={
        **plan['request'], 'release_id': plan['binding']['release_id'],
        'plan_hash': plan['plan_hash'], 'conversation_id': chat, **source,
    })


def submit(client, chat, plan, approval, key):
    return client.post(METRICS + '/runs', json={
        **plan['request'], 'release_id': plan['binding']['release_id'],
        'expected_plan_hash': plan['plan_hash'], 'conversation_id': chat,
        'approval_token': approval['approval_token'], 'idempotency_key': key,
    })


def change(client, item, action):
    return client.post(f"{CONVERSATIONS}/{item['conversation_id']}/{action}", json={
        'operation_id': str(uuid4()), 'expected_version': item['version'],
    })


def test_local_chat_run_is_recovered_only_from_its_verified_source(pilot):
    client = pilot.client
    chat = 'local-conversation-001'
    plan = local_plan(client, chat)
    assert consent(client, chat, plan, local_source_request_id='missing-request').status_code == 409
    approval = ok(consent(client, chat, plan, local_source_request_id=SOURCE))
    run = ok(submit(client, chat, plan, approval, 'local-run-replay-key'))
    assert pilot.warehouse_calls == []
    client.app.state.metric_queries.step()
    restored = ok(client.get('/api/chat/history'))['messages'][0]
    assert restored['run']['id'] == run['id']
    assert restored['run']['state'] == 'succeeded'
    assert len(pilot.warehouse_calls) == 1
    assert ok(submit(client, chat, plan, approval, 'local-run-replay-key'))['id'] == run['id']
    assert pilot.calls == []


def test_reopen_revokes_unused_approval_and_restores_only_the_issuing_chat(pilot):
    client = pilot.client
    a, b = [ok(client.post(CONVERSATIONS, json={'operation_id': str(uuid4())})) for _ in range(2)]
    chat, other = a['conversation_id'], b['conversation_id']
    first = frames(client.post('/api/chat/turn', json={
        'conversation_id': chat, 'request_id': SOURCE, 'question': QUESTION,
        'conversation_version': a['version'],
    }))[-1]['grounding']
    plan = ok(client.post(METRICS + '/preview', json=first['query_suggestion']['request']))
    assert consent(client, other, plan, source_request_id=SOURCE, conversation_version=b['version']).status_code == 409
    expired = ok(consent(client, chat, plan, source_request_id=SOURCE, conversation_version=a['version']))
    reopened = ok(change(client, ok(change(client, a, 'close')), 'reopen'))
    assert submit(client, chat, plan, expired, 'outdated-approval-key').status_code in (403, 409)
    fresh = ok(consent(client, chat, plan, source_request_id=SOURCE, conversation_version=reopened['version']))
    run = ok(submit(client, chat, plan, fresh, 'approved-run-chat-a'))
    assert change(client, reopened, 'close').status_code == 409
    assert client.app.state.metric_queries.step(run['id'])
    closed = ok(change(client, reopened, 'close'))
    historical = ok(client.get(f'{CONVERSATIONS}/{chat}'))
    assert historical['messages'][0]['run']['id'] == run['id']
    ok(change(client, closed, 'reopen'))
    assert ok(client.get(f'{CONVERSATIONS}/{chat}'))['messages'][0]['run']['id'] == run['id']
    assert ok(client.get(f'{CONVERSATIONS}/{other}'))['messages'] == []
    assert ok(submit(client, chat, plan, fresh, 'approved-run-chat-a'))['id'] == run['id']
    assert len(pilot.warehouse_calls) == len(pilot.calls) == 1


def test_identical_local_questions_and_request_ids_have_separate_receipts(pilot):
    client = pilot.client
    chats = [ok(client.post(CONVERSATIONS, json={'operation_id': str(uuid4())})) for _ in range(2)]
    run_ids = []
    for room in chats:
        chat = room['conversation_id']
        plan = local_plan(client, chat)
        approval = ok(consent(client, chat, plan, local_source_request_id=SOURCE, conversation_version=room['version']))
        key = 'chat-test-' + chat
        run = ok(submit(client, chat, plan, approval, key))
        assert client.app.state.metric_queries.step(run['id'])
        assert ok(submit(client, chat, plan, approval, key))['id'] == run['id']
        run_ids.append(run['id'])
    assert run_ids[0] != run_ids[1]
    for room, run_id in zip(chats, run_ids):
        item = ok(client.get(f"{CONVERSATIONS}/{room['conversation_id']}"))['messages'][0]
        assert item['id'] == SOURCE and item['run']['id'] == run_id
    assert len(pilot.warehouse_calls) == 2


def test_local_approval_stays_with_the_issuing_login_and_conversation(pilot):
    owner = pilot.client
    first, second = [ok(owner.post(CONVERSATIONS, json={'operation_id': str(uuid4())}))
                     for _ in range(2)]
    chat, other = first['conversation_id'], second['conversation_id']
    plan = local_plan(owner, chat)
    assert consent(owner, chat, plan).status_code == 409
    assert consent(owner, other, plan, local_source_request_id=SOURCE).status_code == 409
    approval = ok(consent(owner, chat, plan, local_source_request_id=SOURCE))
    assert submit(owner, other, plan, approval, 'wrong-chat-run').status_code == 403
    with TestClient(owner.app, headers={'Origin':'http://testserver'}) as second_login:
        ok(second_login.post('/api/login', json={'username':'owner', 'password':'owner-test-password'}))
        assert submit(second_login, chat, plan, approval, 'wrong-login-run').status_code == 403
        run = ok(submit(owner, chat, plan, approval, 'original-login-run'))
        assert owner.app.state.metric_queries.step(run['id'])
        assert 'run' not in ok(second_login.get(f'{CONVERSATIONS}/{chat}'))['messages'][0]
        assert ok(owner.get(f'{CONVERSATIONS}/{chat}'))['messages'][0]['run']['id'] == run['id']
    assert len(pilot.warehouse_calls) == 1
