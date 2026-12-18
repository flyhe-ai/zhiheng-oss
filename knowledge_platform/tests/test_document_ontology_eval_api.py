import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

from fastapi.testclient import TestClient
import pytest

from kgsp.app import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path/'workspace', run_workers=False), headers={'Origin': 'http://testserver'}) as client:
        client.post('/api/setup', json={'username': 'evaladmin', 'password': 'eval-test-password'})
        yield client


@pytest.fixture
def provider():
    state = {'calls': [], 'fail': False}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['calls'].append(body)
            data = json.dumps({'id': 'synthetic-eval-receipt', 'choices': [{'message': {
                'content': json.dumps({'items': [], 'uncertainties': []})}}],
                'usage': {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30}}).encode()
            self.send_response(503 if state['fail'] else 200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state['url'] = f'http://127.0.0.1:{server.server_port}/v1'
    yield state
    server.shutdown(); server.server_close(); thread.join()


def start(client, case_id='orders_basic', key='eval-idempotent-1'):
    suite = client.get('/api/ontology/evaluation/suite')
    assert suite.status_code == 200, suite.text
    return client.post('/api/ontology/evaluation/runs', json={
        'case_id': case_id, 'expected_dataset_hash': suite.json()['dataset_sha256'], 'idempotency_key': key})


def configure(client, provider):
    assert client.post('/api/development/model', json={'base_url': provider['url'],
        'model': 'eval-synthetic-provider', 'api_key': 'eval-synthetic-provider-secret'}).status_code == 200


def test_missing_configuration_is_explicit_and_does_not_create_run(client):
    result = start(client)
    assert result.status_code == 409
    assert 'Key' in result.json()['detail']
    assert client.get('/api/ontology/evaluation/runs').json()['items'] == []


def test_live_evaluation_never_sends_gold_and_repeated_click_reuses_receipt(client, provider):
    configure(client, provider)
    result = start(client)
    assert result.status_code == 200, result.text
    run = result.json()
    assert run['state'] == 'succeeded'
    assert run['report']['items']['fn'] == 6  # Six independently specified facts in orders_basic.
    assert run['report']['items']['recall'] == 0
    assert run['report']['human_review_required'] is True
    assert run['receipt']['usage']['total_tokens'] == 30
    assert run['elapsed_seconds'] >= 0
    assert start(client).json()['id'] == run['id']
    assert len(provider['calls']) == 1
    context = json.loads(provider['calls'][0]['messages'][-1]['content'])
    assert set(context) == {'contract', 'source_name', 'evidence', 'baseline'}
    assert 'expected_items' not in json.dumps(context) and 'expected_uncertainties' not in json.dumps(context)
    assert client.get('/api/ontology/candidates').json()['items'] == []
    assert 'eval-synthetic-provider-secret' not in json.dumps(run)
    assert client.get('/api/ontology/evaluation/runs/'+run['id']).json()['dataset_sha256'] == run['dataset_sha256']


def test_failed_model_call_is_recorded_and_not_automatically_replayed(client, provider):
    configure(client, provider); provider['fail'] = True
    run = start(client).json()
    assert run['state'] == 'failed'
    assert run['report']['items']['fn'] == 6
    assert run['cost_status'] == 'unknown_provider_failure'
    assert start(client).json()['id'] == run['id']
    assert len(provider['calls']) == 1


def test_dataset_drift_or_changed_idempotent_payload_is_blocked(client, provider):
    configure(client, provider)
    start(client)
    assert start(client, case_id='prompt_injection').status_code == 409
    response = client.post('/api/ontology/evaluation/runs', json={'case_id': 'orders_basic',
        'expected_dataset_hash': '0'*64, 'idempotency_key': 'new-key-with-drift'})
    assert response.status_code == 409
    assert len(provider['calls']) == 1


def test_reader_outsider_and_logged_out_user_cannot_access_evaluation(client):
    for role, groups, username in [('reader', ['team'], 'reader'), ('reviewer', ['other'], 'outsider')]:
        client.post('/api/users', json={'username': username, 'password': 'eval-test-password', 'role': role, 'groups': groups})
    for username in ('reader', 'outsider'):
        client.post('/api/logout')
        client.post('/api/login', json={'username': username, 'password': 'eval-test-password'})
        assert client.get('/api/ontology/evaluation/suite').status_code == 403
        assert client.get('/api/ontology/evaluation/runs').status_code == 403
    client.post('/api/logout')
    assert client.get('/api/ontology/evaluation/suite').status_code == 401
