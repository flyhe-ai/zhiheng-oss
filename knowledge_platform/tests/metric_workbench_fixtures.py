"""Synthetic source cards for the metric workbench's public HTTP acceptance tests."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from kgsp.app import create_app
from kgsp.source_connectors import IntegrationCredentials


WORKBENCH = '/api/semantic/v1/metric-workbench'
LEGACY = '/api/semantic/v1/metric-governance'
SOURCES = '/api/ingestion/sources'
DIRECTORY = '/api/ecommerce/catalog?include_directory=true'
SOURCE_NAMES = {'a': '验收订单报表', 'b': '验收支付报表'}
ORIGIN = {'Origin': 'http://testserver'}
GMV_SQL = 'SELECT SUM(paid_amount) AS gmv FROM fixture.orders WHERE paid = 1'
ORDER_TICKET = 'SUM(paid_amount) / COUNT(DISTINCT order_no)'
USER_TICKET = 'SUM(paid_amount) / COUNT(DISTINCT buyer_id)'


def successful(response):
    assert response.is_success, (
        f'{response.request.method} {response.request.url.path}: '
        f'{response.status_code} {response.text[:900]}'
    )
    return response.json()


def nonce():
    return uuid4().hex


def credentials(username):
    return {'username': username, 'password': f'synthetic-session-{username}'}


def source_cards():
    return {
        'a': {
            101: ('客单价', f'SELECT {ORDER_TICKET} AS average_order_value FROM fixture.orders WHERE paid = 1'),
            102: ('订单 GMV', GMV_SQL),
            103: ('有效订单量', 'SELECT COUNT(DISTINCT order_no) AS valid_order_cnt FROM fixture.orders WHERE valid = 1'),
            104: ('实时gmv-国家', 'SELECT country, COUNT(DISTINCT order_no) AS orders, SUM(paid_amount) AS gmv_cny '
                                   'FROM fixture.orders WHERE paid = 1 GROUP BY country'),
            105: ('当日有效订单量明细', 'SELECT order_no, country FROM fixture.orders'),
            106: ('已完成退款金额', 'SELECT SUM(refund_amount) AS refund_amount FROM fixture.refunds WHERE settled = 1'),
            107: ('监控报表', 'SELECT SUM(value) AS value FROM fixture.observations'),
        },
        'b': {
            101: ('客单价', f'SELECT {USER_TICKET} AS per_customer_amount FROM fixture.orders WHERE paid = 1'),
            102: ('支付 GMV', GMV_SQL),
            103: ('有效交易订单数', 'SELECT COUNT(DISTINCT pay_order_no) AS valid_order_cnt '
                                  'FROM fixture.payments WHERE paid_amount > refund_amount'),
            104: ('GMV 日分布', 'SELECT order_day, SUM(paid_amount) AS gmv FROM fixture.orders '
                               'WHERE paid = 1 GROUP BY order_day'),
        },
    }


class WorkbenchFixture:
    """Only the upstream Metabase transport is synthetic. Every action uses a cookie session."""

    def __init__(self, app, stack):
        self.app = app
        self.stack = stack
        self.cards = source_cards()
        self.observed_at = datetime.now(timezone.utc) - timedelta(days=1)
        self.stale = set()
        self.source_ids = {}
        self.admin = self.client()
        successful(self.admin.post('/api/setup', json=credentials('workbench-admin')))
        app.state.ingestion.transport = httpx.MockTransport(self.metabase)
        for alias, name in SOURCE_NAMES.items():
            source = successful(self.admin.post(SOURCES, json={
                'name': name, 'groups': ['team', f'group-{alias}'], 'provider': 'metabase',
                'config': self.config(alias), 'credential': 'synthetic-fixture-only',
                'schedule_enabled': False,
            }))
            self.source_ids[alias] = source['id']
            self.sync(alias)

    def client(self):
        client = TestClient(self.app, headers=ORIGIN)
        self.stack.callback(client.close)
        return client

    def user(self, username, *, role='reviewer', groups=('team',)):
        login = credentials(username)
        successful(self.admin.post('/api/users', json={**login, 'role': role, 'groups': list(groups)}))
        client = self.client()
        successful(client.post('/api/login', json=login))
        return client

    def config(self, alias):
        return {'base_url': f'https://{alias}.workbench.invalid', 'card_ids': sorted(self.cards[alias])}

    def metabase(self, request):
        alias = request.url.host.split('.')[0]
        assert request.method == 'GET' and request.url.host == f'{alias}.workbench.invalid'
        assert request.url.path.startswith('/api/card/')
        card_id = int(request.url.path.split('/')[-1])
        name, sql = self.cards[alias][card_id]
        last_used = self.observed_at - timedelta(days=180 if (alias, card_id) in self.stale else 0)
        return httpx.Response(200, json={
            'id': card_id, 'name': name, 'last_used_at': last_used.isoformat(),
            'database_id': 3, 'dataset_query': {'type': 'native', 'native': {'query': sql}},
        })

    def scan(self, alias, *, reconfigure=False):
        source_id = self.source_ids[alias]
        path = f'{SOURCES}/{source_id}'
        if reconfigure:
            successful(self.admin.patch(path + '/config', json={'config': self.config(alias)}))
        successful(self.admin.post(path + '/scan', json={'idempotency_key': nonce()}))
        assert successful(self.admin.post('/api/ingestion/tick'))['processed']

    def import_cards(self, alias):
        return successful(self.admin.post(LEGACY + '/import', json={
            'source_id': self.source_ids[alias], 'include_code_metrics': False, 'idempotency_key': nonce(),
        }))

    def sync(self, alias, *, reconfigure=False):
        self.scan(alias, reconfigure=reconfigure)
        return self.import_cards(alias)

    def add_pagination_cards(self):
        for index in range(24):
            self.cards['a'][201 + index] = (f'GMV 分页口径 {index + 1:02}', GMV_SQL)
        self.sync('a', reconfigure=True)

    def revoke(self, alias):
        successful(self.admin.patch(f'{SOURCES}/{self.source_ids[alias]}', json={
            'enabled': True, 'groups': ['restricted'], 'schedule_enabled': False, 'interval_seconds': 3600,
        }))

    def inventory(self):
        """Identify the ingested metric by source, original card ID and selected output."""
        rows = successful(self.admin.get(LEGACY))['items']
        aliases = {value: key for key, value in self.source_ids.items()}
        by_measure = {}
        for row in rows:
            ref, = (e for e in row['evidence'] if e['kind'] == 'metabase_card_definition')
            card_id = int(ref['external_key'].removeprefix('card-').removesuffix('.json'))
            key = (aliases[row['source_id']], card_id, row['lineage'].get('measure'))
            assert key not in by_measure, key
            by_measure[key] = row
        return by_measure

    def source_publication(self, candidate_id):
        path = f'{LEGACY}/{candidate_id}'
        item = successful(self.admin.get(path))
        successful(self.admin.post(path + '/decision', json={
            'expected_hash': item['content_hash'], 'decision': 'new_candidate', 'reason': '核对合成报表原文',
        }))
        return successful(self.admin.post(path + '/publish', json={
            'expected_hash': item['content_hash'], 'expected_version': item['publication']['version'],
            'reason': '保存来源原版供回放',
        }))


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    home = tmp_path / 'metric-workbench'
    monkeypatch.setenv('ZHOSS_HOME', str(home))
    monkeypatch.setenv('ZHOSS_INSTANCE', 'metric-workbench-fixture-' + nonce())
    monkeypatch.setenv('ZHOSS_WAREHOUSE_CONFIG', str(tmp_path / 'no-warehouse.yaml'))
    monkeypatch.setenv('ZHOSS_SQL_PROJECT', str(tmp_path / 'no-external-project'))
    # The parent can supply an isolated candidate build. Otherwise use the existing frontend/dist.
    if candidate_root := os.environ.get('ZHOSS_TEST_FRONTEND_ROOT'):
        candidate_root = Path(candidate_root).resolve()
        assert (candidate_root / 'frontend/dist/index.html').is_file()
        monkeypatch.setattr('kgsp.app.APP_ROOT', candidate_root)
    app = create_app(home, run_workers=False, model_keyring=False,
                     integration_credentials=IntegrationCredentials(home, backend=False))
    assert app.state.store.home.resolve() == home.resolve()
    with ExitStack() as stack:
        yield WorkbenchFixture(app, stack)
