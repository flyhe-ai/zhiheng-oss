"""M04: ten independent HTTP/SSE turns really reach a gated synthetic Saved Agent."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
from uuid import uuid4

import pytest

from chat_conversation_fixtures import EvidenceAgent, pilot_server
from test_semantic_services import remote


@pytest.mark.parametrize('rate_limited', [False, True], ids=['all-complete', 'one-upstream-429'])
def test_ten_inflight_turns_finish_in_their_own_conversations(tmp_path, monkeypatch, remote, rate_limited):
    root = '/api/chat/conversations'
    questions = [f'并行样例{i:02d}：电商 GMV 怎么计算？' for i in range(10)]
    gates = {q: threading.Event() for q in questions}
    entered = {q: threading.Event() for q in questions}
    release_order = [7, 2, 9, 1, 6, 4, 0, 8, 5, 3]

    def hold(question):
        entered[question].set()
        assert gates[question].wait(35), f'gate timed out: {question}'
        return 429 if rate_limited and question == questions[4] else 200

    agent = EvidenceAgent(hold)
    with pilot_server(tmp_path / 'parallel', monkeypatch, remote, agent) as (_, owner, warehouse):
        listing = owner.get(root, params={'state': 'open'})
        assert listing.status_code == 200, listing.text
        assert listing.json()['open_count'] == 0
        conversations = []
        for i in range(10):
            created = owner.post(root, json={'operation_id': str(uuid4())})
            assert created.is_success, created.text
            row = created.json()
            assert row['open_count'] == i + 1 and row['state'] == 'open'
            conversations.append(row)
        assert len({c['conversation_id'] for c in conversations}) == 10

        # Intentionally reuse the request ID across ten different conversations.
        bodies = [{'conversation_id': c['conversation_id'], 'conversation_version': c['version'],
                   'request_id': 'parallel-shared-request', 'question': q} for c, q in zip(conversations, questions)]
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [pool.submit(owner.post, '/api/chat/turn', json=b) for b in bodies]
            try:
                for q, future in zip(questions, futures):
                    if not entered[q].wait(12):
                        pytest.fail(f'{q} did not reach Agent; response={future.result().text if future.done() else "pending"}')
                assert not any(f.done() for f in futures)
                for body in bodies:
                    detail = owner.get(f"{root}/{body['conversation_id']}").json()
                    assert detail['active_request_id'] == body['request_id']
                for i in release_order:
                    gates[questions[i]].set()
                    response = futures[i].result(timeout=12)
                    assert response.status_code == 200, response.text
                    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
                    assert [e['sequence'] for e in events] == list(range(len(events)))
                    assert {e['request_id'] for e in events} == {bodies[i]['request_id']}
                    terminal = [e for e in events if e['type'] in ('error', 'completed', 'cancelled')]
                    assert len(terminal) == 1 and terminal[0] == events[-1]
                    failed = rate_limited and i == 4
                    assert terminal[0]['type'] == ('error' if failed else 'completed'), events
                    detail = owner.get(f"{root}/{bodies[i]['conversation_id']}").json()
                    assert detail['active_request_id'] is None
                    if failed:
                        assert terminal[0].get('code') and not any(m.get('response') for m in detail['messages'])
                    else:
                        grounding = terminal[0]['grounding']
                        assert grounding['facts'] and grounding['citations']
                        assert [(m['id'], m['question'], m['response']['id']) for m in detail['messages']] == [
                            (bodies[i]['request_id'], questions[i], grounding['id'])]
            finally:
                for gate in gates.values():
                    gate.set()
        assert sorted(q for q, _, _ in agent.calls) == sorted(questions)
        assert all(previous is None for _, _, previous in agent.calls)
        assert warehouse.calls == 0
