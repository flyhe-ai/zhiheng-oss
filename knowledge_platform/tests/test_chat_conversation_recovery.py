"""M09: real HTTP across a stopped and newly constructed app over one disposable database."""
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx

from chat_conversation_fixtures import EvidenceAgent, pilot_server
from test_semantic_services import remote


ROOT = '/api/chat/conversations'


def closed_pages(client):
    pages, ids, cursors = [], [], set()
    params = {'state': 'closed'}
    while True:
        response = client.get(ROOT, params=params)
        assert response.is_success, response.text
        page = response.json()
        assert page['open_count'] == 2 and page['limit'] == 10
        pages.append(page)
        ids.extend(row['conversation_id'] for row in page['items'])
        cursor = page['next_cursor']
        if not cursor:
            break
        assert cursor not in cursors and page['items']
        cursors.add(cursor)
        params['cursor'] = cursor
    assert len(pages) >= 2 and len(set(ids)) == len(ids)
    return pages, ids


def create(client):
    response = client.post(ROOT, json={'operation_id': str(uuid4())})
    assert response.is_success, response.text
    return response.json()


def ask(client, chat, question):
    request_id = str(uuid4())
    response = client.post('/api/chat/turn', json={'conversation_id': chat['conversation_id'],
                           'conversation_version': chat['version'], 'question': question, 'request_id': request_id})
    assert response.status_code == 200, response.text
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert len([event for event in events if event['type'] in ('completed', 'cancelled', 'error')]) == 1
    event = events[-1]
    assert event['type'] == 'completed' and event['request_id'] == request_id, event
    return event['grounding']


def test_restart_keeps_tied_pages_and_restores_only_verified_context(tmp_path, monkeypatch, remote):
    agent = EvidenceAgent()
    home = tmp_path / 'restart-chat'
    with pilot_server(home, monkeypatch, remote, agent) as (_, owner, warehouse):
        a, b = create(owner), create(owner)
        archived = set()
        # Freeze only the directory's wall clock; every record and transition still uses public HTTP.
        with monkeypatch.context() as clock:
            fixed = time.time()
            clock.setattr('kgsp.chat_conversations.time', SimpleNamespace(time=lambda: fixed))
            for _ in range(13):
                row = create(owner)
                closed = owner.post(f"{ROOT}/{row['conversation_id']}/close", json={
                    'expected_version': row['version'], 'operation_id': str(uuid4())})
                assert closed.is_success and closed.json()['closed_at'] == fixed
                archived.add(row['conversation_id'])
        pages, order = closed_pages(owner)
        assert set(order) == archived
        for question in ['电商 GMV 怎么计算？', 'GMV 采用哪个字段？', 'GMV 来源是哪张表？']:
            assert ask(owner, a, question)['citations']
        pending = ask(owner, a, '2026-11-05 的 GMV 是多少')
        assert pending['query_suggestion']['status'] == 'needs_clarification'
        assert ask(owner, b, '另一个会话：GMV 有什么口径？')['citations']
        before = {row['conversation_id']: owner.get(ROOT + '/' + row['conversation_id']).json() for row in (a,b)}
        assert sorted(len(d['messages']) for d in before.values()) == [1,4]
        cookies = httpx.Cookies(owner.cookies)
        assert len(agent.calls) == 5 and warehouse.calls == 0

    with pilot_server(home, monkeypatch, remote, agent, existing_cookies=cookies) as (_, owner, warehouse):
        assert closed_pages(owner) == (pages, order)
        assert {r['conversation_id'] for r in owner.get(ROOT, params={'state':'open'}).json()['items']} == set(before)
        for key, detail in before.items():
            assert owner.get(ROOT + '/' + key).json() == detail
        assert len(agent.calls) == 5 and warehouse.calls == 0
        answer = ask(owner, a, '快照 2026-11-06')
        suggestion = answer['query_suggestion']
        assert suggestion['status'] == 'ready'
        assert suggestion['request']['start'] == '2026-11-05' and suggestion['request']['partition'] == '2026-11-06'
        assert agent.calls[-1][2] is None and len(agent.calls) == 6
        assert warehouse.calls == 0
        assert owner.get(ROOT + '/' + b['conversation_id']).json() == before[b['conversation_id']]
