"""Conversation lifecycle through the public, cookie-authenticated chat API."""
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
from threading import Barrier
import uuid

import pytest
from fastapi.testclient import TestClient
from kgsp.chat_history import ChatHistory
from kgsp.kb.db import Database
from kgsp.kb.service import Problem

from test_semantic_services import activated, client, remote


ROOT = '/api/chat/conversations'


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def operation(**fields):
    return {'operation_id': str(uuid.uuid4()), **fields}


def change(client, item, action, **extra):
    return client.post(f"{ROOT}/{item['conversation_id']}/{action}",
                       json=operation(expected_version=item['version'], **extra))


def test_pausing_new_rooms_preserves_old_and_new_clients_history(client, monkeypatch):
    original_op = operation()
    first = ok(client.post(ROOT, json=original_op))
    second = ok(client.post(ROOT, json=operation()))
    closed = ok(change(client, second, 'close'))
    monkeypatch.setenv('ZHOSS_CHAT_ALLOW_NEW_CONVERSATIONS', '0')
    assert client.post(ROOT, json=operation()).status_code == 503
    assert change(client, closed, 'reopen').status_code == 503
    assert client.delete('/api/chat/history', params={'conversation_id':first['conversation_id']}).status_code == 503
    assert ok(client.get('/api/chat/history'))['conversation_id'] == first['conversation_id']
    assert ok(client.get(f"{ROOT}/{closed['conversation_id']}"))['state'] == 'closed'
    assert ok(client.get(ROOT))['open_count'] == 1
    assert ok(client.post(ROOT, json=original_op))['conversation_id'] == first['conversation_id']
    monkeypatch.delenv('ZHOSS_CHAT_ALLOW_NEW_CONVERSATIONS')
    assert ok(change(client, closed, 'reopen'))['open_count'] == 2


def test_two_chats_keep_their_own_turns_through_close_and_reopen(client):
    empty = ok(client.get(ROOT))
    assert (empty['items'], empty['open_count'], empty['limit'], empty['next_cursor']) == ([], 0, 10, None)
    a = ok(client.post(ROOT, json=operation()))
    b = ok(client.post(ROOT, json=operation()))
    assert a['conversation_id'] != b['conversation_id']
    assert (a['title'], a['state'], a['version'], b['open_count']) == ('新会话', 'open', 1, 2)

    activated(client)
    for item, question in ((a, 'GMV 怎么计算？'), (b, '退款金额是什么口径？')):
        ok(client.post('/api/chat/business-answer', json={
            'conversation_id': item['conversation_id'], 'request_id': 'same-turn-id', 'question': question,
        }))
    closed = ok(change(client, a, 'close'))
    assert (closed['state'], closed['version'], closed['open_count']) == ('closed', 2, 1)
    assert [item['conversation_id'] for item in ok(client.get(ROOT))['items']] == [b['conversation_id']]
    assert ok(client.get(ROOT, params={'state':'closed'}))['items'][0]['title'] == 'GMV 怎么计算？'
    reopened = ok(change(client, closed, 'reopen'))
    assert (reopened['conversation_id'], reopened['version'], reopened['open_count']) == (a['conversation_id'], 3, 2)
    for item, question in ((a, 'GMV 怎么计算？'), (b, '退款金额是什么口径？')):
        response = client.get(f"{ROOT}/{item['conversation_id']}")
        detail = ok(response)
        assert response.headers['Cache-Control'] == 'no-store'
        assert detail['active_request_id'] is None
        assert [message['question'] for message in detail['messages']] == [question]
        assert detail['messages'][0]['response']['citations']
    ok(change(client, reopened, 'close'))
    ok(change(client, b, 'close'))
    assert ok(client.get(ROOT))['open_count'] == 0


@pytest.mark.parametrize('contenders', [('create','create'), ('create','reopen'), ('reopen','reopen')])
def test_two_windows_can_take_only_one_last_slot(client, contenders):
    closed = [ok(change(client, ok(client.post(ROOT, json=operation())), 'close')) for _ in range(2)]
    for _ in range(9):
        ok(client.post(ROOT, json=operation()))
    barrier = Barrier(2)

    def contend(index):
        barrier.wait(timeout=4)
        if contenders[index] == 'create':
            return client.post(ROOT, json=operation())
        return change(client, closed[index], 'reopen')

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(contend, (0, 1)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert '10' in next(r.json()['detail'] for r in results if r.status_code == 409)
    listing = ok(client.get(ROOT))
    assert listing['open_count'] == len({i['conversation_id'] for i in listing['items']}) == 10


def test_operation_replay_preserves_original_result_and_never_reverses_newer_state(client):
    key = operation()
    a = ok(client.post(ROOT, json=key))
    b = ok(client.post(ROOT, json=operation()))
    assert ok(client.post(ROOT, json=key)) == a
    close_body = operation(expected_version=1)
    path = f"{ROOT}/{a['conversation_id']}"
    closed = ok(client.post(path+'/close', json=close_body))
    assert ok(client.post(path+'/close', json=close_body)) == closed
    reopened = ok(change(client, closed, 'reopen'))
    assert ok(client.post(path+'/close', json=close_body)) == closed
    assert client.post(path+'/close', json=operation(expected_version=1)).status_code == 409
    assert client.post(f"{ROOT}/{b['conversation_id']}/close", json=close_body).status_code == 409
    assert ok(client.get(path))['version'] == reopened['version'] == 3


def test_startup_migrates_empty_current_and_only_receipted_orphans(client):
    activated(client)
    question = 'GMV 怎么计算？'
    answer = ok(client.post('/api/semantic/v1/ask', json={'question':question}))
    assert ok(client.get(ROOT))['open_count'] == 0
    store = client.app.state.store
    actor = store.one('SELECT id FROM users WHERE username=?', ('reviewer',))['id']
    with store.transaction() as db:
        db.execute('INSERT INTO kp_chat_history_current VALUES (?,?)', (actor,'old-empty-current'))
        for key, request, answer_id in [('old-receipted','old-turn-2',answer['id']),
                                        ('old-receipted','old-turn-1',answer['id']),
                                        ('unverified-chat','old-turn-1','unknown-answer')]:
            db.execute('''INSERT INTO kp_chat_history_turns
                (actor_id,conversation_id,request_id,question,verified_question,answer_id,harness)
                VALUES (?,?,?,?,?,?,0)''', (actor,key,request,question,question,answer_id))
    for _ in range(2):
        ChatHistory(store, lambda:client.app.state.semantic_answers)
        # Initialization alone performs migration, even before the first GET.
        assert store.one('SELECT state FROM kp_chat_conversations WHERE actor_id=? AND conversation_id=?',
                         (actor,'old-empty-current')) == {'state':'open'}
        listing = ok(client.get(ROOT))
        assert listing['open_count'] == 1
        current = listing['items'][0]
        assert (current['conversation_id'],current['title']) == ('old-empty-current','新会话')
        assert ok(client.get('/api/chat/history')) == {'conversation_id':'old-empty-current','messages':[]}
        closed = ok(client.get(ROOT, params={'state':'closed'}))['items']
        assert [i['conversation_id'] for i in closed] == ['old-receipted']
        messages = ok(client.get(ROOT+'/old-receipted'))['messages']
        assert [(m['id'],m['response']['id']) for m in messages] == [('old-turn-2',answer['id']),('old-turn-1',answer['id'])]
        assert client.get(ROOT+'/unverified-chat').status_code == 404
    ok(change(client, current, 'close'))
    ChatHistory(store, lambda:client.app.state.semantic_answers)
    assert ok(client.get(ROOT))['open_count'] == 0
    assert ok(client.get(ROOT+'/old-empty-current'))['state'] == 'closed'


def _hold_in_worker(home, actor_id, key, pipe):
    history = ChatHistory(Database(home), lambda:None)
    pipe.send(history.claim_turn(actor_id, key, 'crashed-request', 1))
    pipe.recv()


def test_live_worker_retains_claim_other_process_death_is_recoverable(client):
    a, b = [ok(client.post(ROOT, json=operation())) for _ in range(2)]
    history = client.app.state.chat_history
    store = client.app.state.store
    actor = store.one('SELECT id FROM users WHERE username=?', ('reviewer',))['id']
    key = a['conversation_id']
    ctx = multiprocessing.get_context('spawn')
    parent, child = ctx.Pipe()
    worker = ctx.Process(target=_hold_in_worker, args=(store.home,actor,key,child))
    worker.start()
    child.close()
    try:
        assert parent.poll(12) and parent.recv() == 1
        # Constructing another instance against the same database must preserve a live owner.
        another = ChatHistory(store, lambda:None)
        assert ok(client.get(f'{ROOT}/{key}'))['active_request_id'] == 'crashed-request'
        with pytest.raises(Problem) as busy:
            another.claim_turn(actor, key, 'another-request', 1)
        assert busy.value.status == 409
        another.release_turn(actor, key, 'crashed-request')
        assert change(client, a, 'close').status_code == 409
        assert history.claim_turn(actor, b['conversation_id'], 'crashed-request', 1) == 1
        history.release_turn(actor, b['conversation_id'], 'crashed-request')
    finally:
        worker.kill()
        worker.join(timeout=5)
        parent.close()
    assert not worker.is_alive()
    detail = ok(client.get(f'{ROOT}/{key}'))
    assert detail['active_request_id'] is None
    assert detail['interrupted_request_id'] == 'crashed-request'
    with pytest.raises(Problem) as unknown:
        history.claim_turn(actor, key, 'crashed-request', 1)
    assert unknown.value.status == 409
    closed = ok(change(client, a, 'close'))
    reopened = ok(change(client, closed, 'reopen'))
    with pytest.raises(Problem) as stale:
        history.claim_turn(actor, key, 'fresh-request', 1)
    assert stale.value.status == 409
    assert history.claim_turn(actor, key, 'fresh-request', reopened['version']) == 3
    history.release_turn(actor, key, 'fresh-request')


def test_legacy_delete_and_import_cannot_replace_a_sibling_or_use_its_answer(client):
    activated(client)
    a, b = [ok(client.post(ROOT, json=operation())) for _ in range(2)]
    question = 'GMV 怎么计算？'
    turn = {'conversation_id':a['conversation_id'], 'question':question, 'request_id':'original-request'}
    answer = ok(client.post('/api/chat/business-answer', json=turn))
    receipt = {**turn, 'answer_id':answer['id']}
    ok(client.post('/api/chat/history/turn', json=receipt))
    assert client.post('/api/chat/history/turn', json={**receipt,'conversation_id':b['conversation_id']}).status_code == 409
    assert client.post('/api/chat/history/turn', json={**receipt,'request_id':'changed-request'}).status_code == 409
    assert client.delete('/api/chat/history').status_code == 409
    assert client.delete('/api/chat/history', params={'conversation_id':b['conversation_id']}).status_code == 409
    rotated = ok(client.delete('/api/chat/history', params={'conversation_id':a['conversation_id']}))
    assert rotated['conversation_id'] not in (a['conversation_id'],b['conversation_id'])
    assert ok(client.get(ROOT+'/'+a['conversation_id']))['messages'][0]['response']['id'] == answer['id']
    assert ok(client.get(ROOT+'/'+b['conversation_id']))['state'] == 'open'
    assert ok(client.get(ROOT))['open_count'] == 2


def test_legacy_append_cannot_interleave_with_an_active_turn(client):
    activated(client)
    question = 'GMV 怎么计算？'
    answer = ok(client.post('/api/semantic/v1/ask', json={'question':question}))
    history = client.app.state.chat_history
    actor = client.app.state.store.one("SELECT id FROM users WHERE username='reviewer'")['id']
    key = 'legacy-conversation'
    history.claim_turn(actor,key,'active-legacy-turn',allow_legacy=True)
    try:
        imported = client.post('/api/chat/history/turn', json={'conversation_id':key,'request_id':'other-request',
                               'question':question,'answer_id':answer['id']})
        assert imported.status_code == 409
        assert ok(client.get('/api/chat/history'))['messages'] == []
    finally:
        history.release_turn(actor,key,'active-legacy-turn')


def test_legacy_import_cannot_overwrite_an_unconfirmed_server_request(client):
    turn = {'conversation_id':'legacy-conversation','request_id':'reserved-request','question':'GMV 怎么计算？'}
    # The service reserves the request before discovering that no release exists.
    assert client.post('/api/chat/business-answer',json=turn).status_code == 409
    activated(client)
    answer = ok(client.post('/api/semantic/v1/ask', json={'question':turn['question']}))
    assert client.post('/api/chat/history/turn',json={**turn,'answer_id':answer['id']}).status_code == 409
    assert ok(client.get('/api/chat/history'))['messages'] == []


def test_foreign_and_absent_directory_targets_are_indistinguishable(client):
    a = ok(client.post(ROOT,json=operation()))
    ok(client.post('/api/users',json={'username':'reader','password':'reader-test-password','role':'reader'}))
    with TestClient(client.app, headers={'Origin':'http://testserver'}) as other:
        assert other.get(ROOT).status_code == 401
        ok(other.post('/api/login',json={'username':'reader','password':'reader-test-password'}))
        assert ok(other.get(ROOT))['items'] == []
        for key in (a['conversation_id'],'absent-conversation'):
            assert other.get(f'{ROOT}/{key}').status_code == 404
            for action in ('close','reopen'):
                assert other.post(f'{ROOT}/{key}/{action}',json=operation(expected_version=1)).status_code == 404
        assert ok(other.get(ROOT))['open_count'] == 0
    assert ok(client.get(ROOT))['open_count'] == 1


def test_closed_keyset_pages_break_timestamp_ties_and_reject_bad_cursors(client):
    keys = []
    for _ in range(13):
        item = ok(change(client, ok(client.post(ROOT,json=operation())), 'close'))
        keys.append(item['conversation_id'])
    with client.app.state.store.transaction() as db:
        db.execute('UPDATE kp_chat_conversations SET closed_at=1234.5')
    first = ok(client.get(ROOT,params={'state':'closed'}))
    assert first['next_cursor']
    second = ok(client.get(ROOT,params={'state':'closed','cursor':first['next_cursor']}))
    assert second['next_cursor'] is None
    assert [i['conversation_id'] for i in first['items']+second['items']] == sorted(keys,reverse=True)
    for params in ({'state':'open','cursor':first['next_cursor']}, {'state':'closed','cursor':'broken'}):
        assert client.get(ROOT,params=params).status_code == 400


def test_storage_failure_rolls_back_state_and_same_operation_can_retry(client):
    a = ok(client.post(ROOT,json=operation()))
    store = client.app.state.store
    path = f"{ROOT}/{a['conversation_id']}/close"
    body = operation(expected_version=1)
    with store.transaction() as db:
        db.execute("""CREATE TRIGGER reject_record BEFORE INSERT ON kp_chat_conversation_operations
            BEGIN SELECT RAISE(ABORT,'injected storage failure'); END""")
    try:
        assert client.post(path,json=body).status_code == 409
        assert ok(client.get(ROOT+'/{}'.format(a['conversation_id'])))['state'] == 'open'
        assert ok(client.get(ROOT))['open_count'] == 1
    finally:
        with store.transaction() as db:
            db.execute('DROP TRIGGER reject_record')
    closed = ok(client.post(path,json=body))
    assert closed['version'] == 2 and closed['open_count'] == 0
    assert ok(client.post(path,json=body)) == closed


def test_lifecycle_validation_returns_a_chinese_detail_string(client):
    a = ok(client.post(ROOT,json=operation()))
    for path, body in [(ROOT,{}), (f"{ROOT}/{a['conversation_id']}/close",operation(expected_version=False))]:
        response = client.post(path,json=body)
        assert response.status_code == 422
        message = response.json()['detail']
        assert isinstance(message,str) and any('\u4e00' <= char <= '\u9fff' for char in message)


def test_legacy_first_send_cannot_adopt_an_unverified_orphan(client):
    store = client.app.state.store
    actor = store.one("SELECT id FROM users WHERE username='reviewer'")['id']
    with store.transaction() as db:
        db.execute('''INSERT INTO kp_chat_history_turns
            (actor_id,conversation_id,request_id,question,verified_question,answer_id,harness)
            VALUES (?,'orphan-conversation','orphan-request','旧问题','旧问题','missing-answer',0)''', (actor,))
    with pytest.raises(Problem) as missing:
        client.app.state.chat_history.claim_turn(actor,'orphan-conversation','new-request',allow_legacy=True)
    assert missing.value.status == 404
    assert ok(client.get(ROOT))['open_count'] == 0
    assert client.get(ROOT+'/orphan-conversation').status_code == 404


def test_legacy_delete_cannot_rotate_an_implicitly_switched_or_reopened_target(client):
    a, b = [ok(client.post(ROOT,json=operation())) for _ in range(2)]
    closed = ok(change(client,a,'close'))
    # An old tab may still mean A. The new default is B, even though only one chat is open.
    assert client.delete('/api/chat/history').status_code == 409
    ok(change(client,b,'close'))
    reopened = ok(change(client,closed,'reopen'))
    assert client.delete('/api/chat/history', params={'conversation_id':a['conversation_id']}).status_code == 409
    assert ok(client.get(ROOT+'/'+a['conversation_id']))['version'] == reopened['version']


@pytest.mark.parametrize('state', ['queued','running','cancel_requested'])
def test_close_checks_an_approved_run_and_leaves_other_chats_available(client, state):
    a, b = [ok(client.post(ROOT,json=operation())) for _ in range(2)]
    store = client.app.state.store
    actor = store.one("SELECT id FROM users WHERE username='reviewer'")['id']
    # Synthetic linked rows put the worker at a precise point without dispatching a query.
    with store.transaction() as db:
        db.execute('''INSERT INTO kp_metric_approvals
            (id,token_hash,actor_id,session_hash,conversation_id,plan_hash,created,expires,consumed,run_id)
            VALUES ('approval','token',?,'session',?,'plan',1,2,1,'run')''', (actor,a['conversation_id']))
        db.execute('''INSERT INTO kp_metric_runs
            (id,actor_id,approval_id,credential,plan,plan_hash,state,created)
            VALUES ('run',?,'approval','{}','{}','plan',?,1)''', (actor,state))
    assert change(client,a,'close').status_code == 409
    assert client.delete('/api/chat/history',params={'conversation_id':a['conversation_id']}).status_code == 409
    assert ok(change(client,b,'close'))['open_count'] == 1
    with store.transaction() as db:
        db.execute("UPDATE kp_metric_runs SET state='failed' WHERE id='run'")
    assert ok(change(client,a,'close'))['open_count'] == 0
