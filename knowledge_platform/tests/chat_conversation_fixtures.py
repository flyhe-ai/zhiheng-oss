"""Public HTTP fixtures for the isolated multi-conversation acceptance tests."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import re
import socket
import threading
import time
from uuid import uuid4

import httpx
import uvicorn

from kgsp.app import create_app
from kgsp.semantic_projection import SemanticProjector
from kgsp.store import initialize
from test_semantic_services import activated


def use_candidate(monkeypatch):
    root = os.environ.get('ZHOSS_TEST_FRONTEND_ROOT')
    if root:
        candidate = Path(root).resolve()
        assert (candidate / 'frontend/dist/index.html').is_file()
        monkeypatch.setattr('kgsp.app.APP_ROOT', candidate)


def run_browser(script, base, *, timeout=120, **extra_env):
    result = subprocess.run(['node', str(Path(__file__).with_name(script))],
                            env=os.environ | {'ZHOSS_TEST_URL': base} | extra_env,
                            capture_output=True, text=True, timeout=timeout)
    assert result.returncode == 0, result.stdout + result.stderr
    print(result.stdout.strip())


@contextmanager
def serve(app, *, query_worker=False):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        assert port not in (8527, 3080)
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
        worker = app.state.metric_queries
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started or not thread.is_alive():
                    break
                time.sleep(.025)
            assert server.started
            if query_worker:
                worker.thread.start()
            yield f'http://127.0.0.1:{port}'
        finally:
            if query_worker:
                worker.stop.set()
                if worker.thread.is_alive():
                    worker.thread.join(10)
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive(), 'isolated HTTP server did not stop'


class EvidenceAgent:
    """Synthetic Saved Agent at the Responses boundary. Obtain the actual MCP ask receipt."""
    def __init__(self, before_response=None):
        self.before_response = before_response
        self.calls = []
        self.token = None
        self.app = None

    async def __call__(self, request):
        assert request.method == 'POST' and request.url.path == '/api/agents/v1/responses'
        payload = json.loads(request.content)
        assert payload['model'] == 'synthetic-saved-agent' and payload['stream'] is True
        match = re.search(r'当前问题：(.*)$', payload['input'], flags=re.DOTALL)
        assert match, 'expected a grounded ask, rather than a receipt explanation'
        question = json.loads(match.group(1))
        response_id = 'synthetic-response-' + uuid4().hex
        self.calls.append((question, response_id, payload.get('previous_response_id')))
        if self.before_response:
            status = await asyncio.to_thread(self.before_response, question)
            if status != 200:
                return httpx.Response(status)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver') as mcp:
            result = await mcp.post('/mcp', headers={'Authorization': 'Bearer ' + self.token},
                                    json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                          'params': {'name': 'ask', 'arguments': {'question': question, 'limit': 1}}})
        assert result.status_code == 200, result.text
        receipt = result.json()['result']
        assert not receipt.get('isError'), receipt
        output = [
            {'type': 'function_call', 'name': 'ask_mcp_zhiheng', 'call_id': 'ask-1',
             'arguments': json.dumps({'question': question}, ensure_ascii=False)},
            {'type': 'function_call_output', 'call_id': 'ask-1', 'output': receipt['content'][0]['text']},
        ]
        event = {'type': 'response.completed', 'response': {'id': response_id, 'status': 'completed', 'output': output}}
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              text='data: ' + json.dumps(event, ensure_ascii=False) + '\n\n')


class NoExecutionWarehouse:
    def __init__(self):
        self.calls = 0

    def execute_governed(self, *args):
        self.calls += 1
        raise AssertionError('this flow never approves a query')

    execute = execute_governed


@contextmanager
def pilot_server(home, monkeypatch, remote, agent, *, existing_cookies=None):
    monkeypatch.setenv('ZHOSS_LIBRECHAT_BUSINESS_PILOT', '1')
    monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_ASK_TOOL_NAME', 'ask_mcp_zhiheng')
    warehouse = NoExecutionWarehouse()
    app = create_app(home, run_workers=False, warehouse=warehouse,
                     semantic_projector=SemanticProjector(initialize(home), transport=remote[1]),
                     harness_config={'base_url': 'http://synthetic-agent', 'agent_id': 'synthetic-saved-agent', 'api_key': 'synthetic'},
                     harness_transport=httpx.MockTransport(agent))
    agent.app = app
    with serve(app) as base, httpx.Client(base_url=base, headers={'Origin': base}, cookies=existing_cookies,
                                           timeout=45, trust_env=False) as owner:
        if existing_cookies is not None:
            assert owner.get('/api/status').json()['user']['username'] == 'multi-owner'
            yield base, owner, warehouse
            return
        setup = owner.post('/api/setup', json={'username': 'multi-owner', 'password': 'multi-browser-password'})
        assert setup.status_code == 200, setup.text
        issued = owner.post('/api/semantic/v1/access-tokens', json={'name': 'multi-pilot', 'days': 1})
        assert issued.status_code == 200, issued.text
        agent.token = issued.json()['token']
        monkeypatch.setenv('ZHOSS_LIBRECHAT_MCP_TOKEN_ID', issued.json()['id'])
        activated(owner)
        yield base, owner, warehouse
