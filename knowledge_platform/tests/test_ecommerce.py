"""Public API acceptance for the first ecommerce slice; all state is isolated."""
import pytest
from fastapi.testclient import TestClient
from kgsp.app import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / 'workspace', run_workers=False)
    with TestClient(app, headers={'Origin': 'http://testserver'}) as c:
        assert c.post('/api/setup', json={
            'username': 'test-admin', 'password': 'temporary-test-password',
        }).status_code == 200
        yield c


def test_three_metrics_keep_approval_and_refund_ambiguity(client):
    response = client.get('/api/ecommerce/catalog')
    assert response.status_code == 200
    items = {item['id']: item for item in response.json()['items']}
    assert set(items) == {'ec_gmv', 'ec_valid_order_cnt', 'ec_refund_amount'}
    assert items['ec_gmv']['business_status'] == 'approved'
    assert items['ec_valid_order_cnt']['business_status'] == 'pending'
    refund = items['ec_refund_amount']
    assert refund['business_status'] == 'pending_time' and refund['scope_status'] == 'approved'
    assert not refund['can_trial']
    assert len(refund['alternatives']) == 2
    assert all(item['evidence'] and not item['published'] for item in items.values())


def test_gmv_preview_executes_one_snapshot_without_changing_business_filters(client):
    import duckdb
    response = client.post('/api/ecommerce/preview', json={
        'metric_id': 'ec_gmv', 'start': '2026-11-09', 'end': '2026-11-10', 'partition': '2026-11-11',
    })
    assert response.status_code == 200, response.text
    plan = response.json()
    sql = plan['sql']
    assert not sql.lstrip().upper().startswith('WITH')
    with duckdb.connect() as db:
        db.execute('CREATE SCHEMA dws_ec')
        db.execute('CREATE TABLE dws_ec.dws_trade_order_detail (order_time TIMESTAMP, order_amt DECIMAL(18,2), order_create_type INT, data_dt VARCHAR)')
        db.execute("""INSERT INTO dws_ec.dws_trade_order_detail VALUES
          ('2026-11-10 10:00:00',10.10,0,'2026-11-11'),
          ('2026-11-10 10:00:00',20.20,0,'2026-11-11'),
          ('2026-11-10 12:00:00',5.00,1,'2026-11-11'),
          ('2026-11-10 13:00:00',7.00,2,'2026-11-11'),
          ('2026-11-10 10:00:00',999,10,'2026-11-11'),
          ('2026-11-10 10:00:00',10.10,0,'2026-11-10'),
          ('2026-11-08 10:00:00',1000,0,'2026-11-11'),
          ('2026-11-10 10:00:00',NULL,0,'2026-11-11')""")
        result = db.execute(sql).fetchall()
    assert len(result) == 1  # absent date is not fabricated as zero
    assert result[0][0] == '2026-11-10'
    assert str(result[0][1]) == '42.30'
    assert result[0][2:] == (5, 1, 0)
    assert plan['content_hash'] and plan['evidence'] and plan['scope'] == 'trial'


def test_excluded_legacy_order_source_cannot_be_previewed_or_queued(client):
    body={'metric_id':'ec_valid_order_cnt','start':'2026-11-10','end':'2026-11-10','partition':'2026-11-11'}
    response=client.post('/api/ecommerce/preview',json=body)
    assert response.status_code==200
    plan=response.json()
    assert plan['can_trial'] is False and plan['sql'] is None
    assert plan['technical_status']=='excluded_source'
    assert any('已排除' in item for item in plan['limitations'])
    assert client.post('/api/ecommerce/query',json=body|{'expected_hash':plan['content_hash']}).status_code==409


@pytest.mark.parametrize('change', [
    {'start': '2026-09-01'}, {'end': '2026-11-12'}, {'partition': "2026-11-11'"},
    {'sql': 'DROP TABLE x'}, {'expected_hash': '0' * 64},
])
def test_preview_rejects_unbounded_injected_or_stale_requests(client, change):
    response = client.post('/api/ecommerce/preview', json={
        'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11', **change,
    })
    assert response.status_code in {400, 409, 422}


def test_refund_preview_explains_why_it_cannot_execute(client):
    response = client.post('/api/ecommerce/preview', json={
        'metric_id': 'ec_refund_amount', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11',
    })
    assert response.status_code == 200
    assert response.json()['sql'] is None
    assert not response.json()['can_trial']


def test_trial_requires_current_preview_and_preserves_result_receipt(client):
    request = {'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}
    assert client.post('/api/ecommerce/query', json=request).status_code == 400
    plan = client.post('/api/ecommerce/preview', json=request).json()
    created = client.post('/api/ecommerce/query', json={**request, 'expected_hash': plan['content_hash']})
    assert created.status_code == 200, created.text
    receipt = client.get('/api/ecommerce/runs/' + created.json()['id']).json()
    assert receipt['state'] == 'queued'
    assert receipt['plan']['sql'] == plan['sql']
    assert receipt['plan']['content_hash'] == plan['content_hash']
    assert receipt['result'] is None
    assert client.post('/api/ecommerce/runs/' + receipt['id'] + '/cancel').status_code == 200
    assert client.get('/api/ecommerce/runs/' + receipt['id']).json()['state'] == 'cancelled'


def test_worker_returns_decimal_receipt_from_warehouse_boundary(tmp_path):
    from decimal import Decimal

    class Warehouse:
        def execute(self, sql, cancelled):
            assert sql.startswith('SELECT') and not cancelled()
            return [{'business_date': '2026-11-10', 'value': Decimal('42.30'), 'source_rows': 5, 'null_values': 1, 'invalid_values': 0}]

    app = create_app(tmp_path / 'workspace', run_workers=False, warehouse=Warehouse())
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        client.post('/api/setup', json={'username': 'admin', 'password': 'temporary-test-password'})
        request = {'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}
        plan = client.post('/api/ecommerce/preview', json=request).json()
        queued = client.post('/api/ecommerce/query', json={**request, 'expected_hash': plan['content_hash']}).json()
        assert app.state.ecommerce_worker.step()
        receipt = client.get('/api/ecommerce/runs/' + queued['id']).json()
        assert receipt['state'] == 'succeeded', receipt
        assert receipt['result']['rows'][0]['value'] == '42.30'
        assert receipt['result']['scope'] == 'trial'
        assert receipt['result']['warnings']
        assert receipt['finished'] >= receipt['started'] >= receipt['created']


def test_graph_has_evidenced_field_edges_and_explicit_provenance(client):
    response = client.get('/api/ecommerce/graph/ec_gmv')
    assert response.status_code == 200
    graph = response.json()
    assert graph['provenance'] == 'local_semantic_sources'
    nodes = {n['id']: n for n in graph['nodes']}
    assert any(n['label'] == 'order_amt' and n['kind'] == 'field' for n in nodes.values())
    for edge in graph['edges']:
        assert edge['source'] in nodes and edge['target'] in nodes
        assert edge['evidence']
    assert client.get('/api/ecommerce/graph/unknown').status_code == 404


def test_auth_scope_and_unpublished_execution_roles(client):
    request = {'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}
    app = client.app
    anonymous = TestClient(app)
    assert anonymous.get('/api/ecommerce/catalog').status_code == 401
    for role, groups in [('reader', ['team']), ('agent', ['team']), ('reviewer', [])]:
        client.post('/api/users', json={'username': role, 'password': 'temporary-test-password', 'role': role, 'groups': groups})
        with TestClient(app, headers={'Origin': 'http://testserver'}) as member:
            member.post('/api/login', json={'username': role, 'password': 'temporary-test-password'})
            assert member.get('/api/ecommerce/catalog').status_code == (200 if groups else 403)
            assert member.post('/api/ecommerce/query', json={**request, 'expected_hash': '0' * 64}).status_code == 403
    refund = {**request, 'metric_id': 'ec_refund_amount'}
    plan = client.post('/api/ecommerce/preview', json=refund).json()
    assert client.post('/api/ecommerce/query', json={**refund, 'expected_hash': plan['content_hash']}).status_code == 409


def test_changed_source_blocks_queued_execution_and_old_receipt(tmp_path):
    import shutil
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for relative in ['glossary.yaml', 'semantic_layer/scenarios/ecommerce_core/semantic.yaml',
                     'semantic_layer/scenarios/ecommerce_core/business_review_status.yaml', 'semantic_layer/shared/concepts.yaml',
                     'semantic_layer/shared/entities.yaml', 'knowledge_platform/contracts/ecommerce-decisions.yaml']:
        destination = tmp_path / 'source' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, destination)

    class UnusedWarehouse:
        called = False
        def execute(self, sql, cancelled):
            self.called = True
            raise AssertionError('stale source must not reach the warehouse')

    warehouse = UnusedWarehouse()
    app = create_app(tmp_path / 'workspace', run_workers=False, ecommerce_root=tmp_path / 'source', warehouse=warehouse)
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        client.post('/api/setup', json={'username': 'admin', 'password': 'temporary-test-password'})
        request = {'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}
        plan = client.post('/api/ecommerce/preview', json=request).json()
        key = client.post('/api/ecommerce/query', json={**request, 'expected_hash': plan['content_hash']}).json()['id']
        with (tmp_path / 'source/glossary.yaml').open('a') as file:
            file.write('\n# source version changed\n')
        assert app.state.ecommerce_worker.step()
        assert not warehouse.called
        assert client.get('/api/ecommerce/runs/' + key).status_code == 409
        assert client.post('/api/ecommerce/query', json={**request, 'expected_hash': plan['content_hash']}).status_code == 409
        assert client.get('/api/ecommerce/runs').json()[0]['state'] == 'stale'


def test_source_change_does_not_prevent_cancelling_a_queued_trial(tmp_path):
    import shutil
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    relatives = ['glossary.yaml', 'semantic_layer/scenarios/ecommerce_core/semantic.yaml',
                 'semantic_layer/scenarios/ecommerce_core/business_review_status.yaml',
                 'semantic_layer/shared/concepts.yaml', 'semantic_layer/shared/entities.yaml',
                 'knowledge_platform/contracts/ecommerce-decisions.yaml']
    for relative in relatives:
        destination = tmp_path / 'source' / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / relative, destination)
    app = create_app(tmp_path / 'workspace', run_workers=False, ecommerce_root=tmp_path / 'source')
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        client.post('/api/setup', json={'username': 'admin', 'password': 'temporary-test-password'})
        request = {'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}
        plan = client.post('/api/ecommerce/preview', json=request).json()
        key = client.post('/api/ecommerce/query', json={**request, 'expected_hash': plan['content_hash']}).json()['id']
        (tmp_path / 'source/glossary.yaml').unlink()
        response = client.post('/api/ecommerce/runs/' + key + '/cancel')
        assert response.status_code == 200
        assert response.json()['state'] == 'cancelled'
        assert not app.state.ecommerce_worker.step()


@pytest.mark.parametrize('variant,expected', [('empty', 'succeeded'), ('invalid', 'failed'), ('unknown', 'outcome_unknown'), ('cancel', 'cancelled')])
def test_warehouse_empty_invalid_and_unconfirmed_cancellation_are_distinct(tmp_path, variant, expected):
    from decimal import Decimal
    from kgsp.warehouse import WarehouseError

    class Warehouse:
        def execute(self, sql, cancelled):
            if variant == 'empty':
                return []
            if variant == 'invalid':
                return [{'business_date': '2026-11-10', 'value': Decimal('2.00'), 'source_rows': 2, 'null_values': 0, 'invalid_values': 1}]
            if variant == 'unknown':
                raise WarehouseError('cancel_unconfirmed', '停止状态待核查', 'outcome_unknown')
            raise WarehouseError('cancelled', '数仓已确认停止', 'cancelled')

    app = create_app(tmp_path / 'workspace', run_workers=False, warehouse=Warehouse())
    with TestClient(app, headers={'Origin': 'http://testserver'}) as client:
        client.post('/api/setup', json={'username': 'admin', 'password': 'temporary-test-password'})
        request = {'metric_id': 'ec_gmv', 'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}
        plan = client.post('/api/ecommerce/preview', json=request).json()
        key = client.post('/api/ecommerce/query', json={**request, 'expected_hash': plan['content_hash']}).json()['id']
        assert app.state.ecommerce_worker.step()
        result = client.get('/api/ecommerce/runs/' + key).json()
        assert result['state'] == expected
        if variant == 'empty':
            assert result['result']['rows'] == [] and result['result']['data_state'] == 'no_data'
        else:
            assert result['result'] is None
