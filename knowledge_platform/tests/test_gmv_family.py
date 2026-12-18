"""GMV family acceptance through FastAPI, the trial worker and isolated order facts."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import duckdb
import pytest
from fastapi.testclient import TestClient
from sqlglot import exp, parse_one

from kgsp.app import create_app
from kgsp.semantic_projection import SemanticProjector
from kgsp.source_connectors import IntegrationCredentials
from kgsp.store import initialize
from kgsp.warehouse import SparkWarehouse
from chat_conversation_fixtures import run_browser, serve, use_candidate
from test_dual_entity_release import switch
from test_metric_governance import (
    action_body, approve_candidate, checked, import_card, item_url, metabase_source, scan_card,
)
from test_semantic_services import activated, remote

API = '/api/ecommerce'
SEMANTIC = '/api/semantic/v1'
BASE = 'ec_gmv'
DAY = 'ec_gmv_selected_day'
DAILY = 'ec_gmv_daily'
HOUR = 'ec_gmv_hourly'
RATE = 'ec_gmv_day_change_rate'
FAMILY = {BASE, DAY, DAILY, HOUR, RATE}
# Recorded from the legacy catalog before the family was added.
# Pinned to the public fixture with explicit SUM(order_amt) and reviewed exclusions.
BASE_HASH = 'd842d08e6132e265526f80c6664bed2c59d4d963ad76a4868988d338311af7e4'
MONTH_END = '2026-02-28'
MONTH_START = '2026-03-01'
SNAPSHOT = '2026-03-15'
ORIGIN = {'Origin': 'http://testserver'}


class OrderFacts:
    """Only the warehouse boundary is replaced. Every submitted plan runs as SQL."""

    def __init__(self):
        # Same price on different orders, two lines on A, midnight, a return,
        # mixed/all NULL groups, both excluded types and a second full snapshot.
        self.rows = [
            ('P', '1', '2026-02-28 23:59:59', '40.00', 0, SNAPSHOT),
            ('A', '1', '2026-03-01 00:00:00', '14.25', 0, SNAPSHOT),
            ('B', '1', '2026-03-01 00:59:59', '14.25', 1, SNAPSHOT),
            ('C', '1', '2026-03-01 04:01:00', None, 2, SNAPSHOT),
            ('A', '2', '2026-03-01 12:01:00', '25.75', 1, SNAPSHOT),
            ('D', '1', '2026-03-01 12:01:00', None, 1, SNAPSHOT),
            ('R', '1', '2026-03-01 23:59:59', '-4.25', 0, SNAPSHOT),
            ('Z', '1', '2026-03-02 00:00:00', '0.00', 0, SNAPSHOT),
            ('N', '1', '2026-03-03 09:00:00', '-5.00', 0, SNAPSHOT),
            ('S', '1', '2026-03-04 09:00:00', '7.50', 0, SNAPSHOT),
            ('G', '1', '2026-03-06 09:00:00', '9.00', 0, SNAPSHOT),
            ('U', '1', '2026-03-07 09:00:00', None, 0, SNAPSHOT),
            ('V', '1', '2026-03-08 09:00:00', '15.00', 0, SNAPSHOT),
            ('K', '1', '2026-03-11 08:00:00', '120.00', 0, SNAPSHOT),
            ('L', '1', '2026-03-12 08:00:00', '123.75', 0, SNAPSHOT),
            ('X', '1', '2026-03-01 01:00:00', 'not-money', 10, SNAPSHOT),
            ('Y', '1', '2026-03-01 02:00:00', '800.00', None, SNAPSHOT),
            ('P', '1', '2026-02-28 23:59:59', '3.00', 0, '2026-03-14'),
            ('A', '1', '2026-03-01 00:00:00', '900.00', 0, '2026-03-14'),
            ('M', '1', '2026-03-05 08:00:00', '700.00', 0, '2026-03-14'),
        ]
        self.executed = []
        self.errors = []

    def status(self):
        return {'configured': True, 'driver_available': True, 'engine': 'isolated DuckDB'}

    def execute(self, sql, cancelled):
        assert not cancelled()
        self.executed.append(sql)
        try:
            assert parse_one(sql, read='spark').find(exp.With) is None
            SparkWarehouse.check_sql(sql)
            # All five Spark templates also run verbatim in DuckDB.
            with duckdb.connect(config={'enable_external_access': 'false'}) as db:
                db.execute('CREATE SCHEMA dws_ec')
                db.execute('''CREATE TABLE dws_ec.dws_trade_order_detail (
                      order_no VARCHAR
                    , sku_id VARCHAR
                    , order_time TIMESTAMP
                    , order_amt VARCHAR
                    , order_create_type INTEGER
                    , data_dt VARCHAR
                )''')
                db.executemany('INSERT INTO dws_ec.dws_trade_order_detail VALUES (?,?,?,?,?,?)', self.rows)
                result = db.execute(sql)
                columns = [col[0] for col in result.description]
                return [dict(zip(columns, row)) for row in result.fetchall()]
        except Exception as exc:
            self.errors.append(f'{type(exc).__name__}: {exc}')
            raise


@pytest.fixture
def facts():
    return OrderFacts()


@pytest.fixture
def app(tmp_path, monkeypatch, facts, remote):
    use_candidate(monkeypatch)
    home = tmp_path / 'gmv-family'
    return create_app(home, run_workers=False, warehouse=facts, model_keyring=False,
                      integration_credentials=IntegrationCredentials(home, backend=False),
                      semantic_projector=SemanticProjector(initialize(home), transport=remote[1]))


@pytest.fixture
def client(app):
    with TestClient(app, headers=ORIGIN) as session:
        checked(session.post('/api/setup', json={'username': 'family-admin', 'password': 'family-test-password'}))
        yield session


def request(metric, start=MONTH_START, end=None, partition=SNAPSHOT):
    return {'metric_id': metric, 'start': start, 'end': end or start, 'partition': partition}


def preview(client, body):
    plan = checked(client.post(API + '/preview', json=body))
    assert plan['metric_id'] == body['metric_id'] and plan['request'] == body
    assert plan['can_trial'] and plan['sql']
    assert isinstance(plan['plan_hash'], str) and plan['plan_hash']
    return plan


def submission(plan, key):
    return {**plan['request'], 'expected_hash': plan['content_hash'],
            'expected_plan_hash': plan['plan_hash'], 'idempotency_key': key}


def execute(client, body, key='family-execution-01', *, success=True):
    plan = preview(client, body)
    run = checked(client.post(API + '/query', json=submission(plan, key)))
    assert client.app.state.ecommerce_worker.step()
    receipt = checked(client.get(API + '/runs/' + run['id']))
    warehouse = client.app.state.ecommerce_worker.warehouse
    assert not warehouse.errors, warehouse.errors
    assert warehouse.executed, receipt
    assert warehouse.executed[-1] == receipt['plan']['sql'] == plan['sql']
    assert receipt['plan']['request'] == plan['request'] == body
    assert receipt['plan']['plan_hash'] == plan['plan_hash']
    assert receipt['finished'] >= receipt['started'] >= receipt['created']
    if success:
        assert receipt['state'] == 'succeeded', receipt
        assert receipt['result']['unit'] == ('%' if body['metric_id'] == RATE else '元')
        assert receipt['result']['published'] is False
    return receipt


def test_opt_in_family_keeps_legacy_digest_actions_and_published_count_report(client, metabase_source, facts):
    original = checked(client.get(API + '/catalog'))
    original_items = {row['id']: row for row in original['items']}
    assert set(original_items) == {BASE, 'ec_valid_order_cnt', 'ec_refund_amount'}
    assert 'metric_family' not in original and original_items[BASE]['content_hash'] == BASE_HASH
    # Install a real catalog entry from synthetic, isolated Metabase input.
    source_id, card = metabase_source
    card['name'] = '当日分小时交易转化 · 有效订单数'
    card['dataset_query']['native']['query'] = 'SELECT COUNT(DISTINCT order_no) AS valid_orders FROM dws_ec.report_orders'
    scan_card(client, source_id, 'family-count-card')
    reviewed = approve_candidate(client, import_card(client, source_id))
    published = checked(client.post(item_url(reviewed) + '/publish', json=action_body(reviewed, '核对订单计数')))
    old = checked(client.get(API + '/catalog', params={'include_directory': True}))
    listed = checked(client.get(API + '/catalog', params={'include_family': True, 'include_directory': True}))
    nodes = listed['metric_family']['nodes']
    assert len(nodes) == 5 and {n['id'] for n in nodes} == FAMILY
    assert {node['id']: (node['kind'], node['depends_on']) for node in nodes} == {
        BASE: ('atomic', []), DAY: ('derived', [BASE]), DAILY: ('derived', [BASE]),
        HOUR: ('derived', [BASE]), RATE: ('composite', [DAY]),
    }
    by_id = {r['id']: r for r in listed['items']}
    assert set(by_id) == {r['id'] for r in old['items']} | FAMILY
    assert by_id[BASE] == original_items[BASE]
    report = by_id[published['id']]
    assert report == next(r for r in old['items'] if r['id'] == published['id'])
    assert report['directory_only'] and 'COUNT(DISTINCT' in report['source_sql'].upper()
    assert client.post(API + '/preview', json=request(published['id'])).status_code == 404
    before = preview(client, request(RATE))
    checked(client.post(item_url(published) + '/withdraw', json=action_body(published, '撤下独立来源报表')))
    after = checked(client.get(API + '/catalog?include_family=true&include_directory=true'))
    assert published['id'] not in {item['id'] for item in after['items']}
    assert after['metric_family'] == listed['metric_family']
    assert preview(client, request(RATE)) == before
    actions = {a['id']: a for a in checked(client.get('/api/ontology/model'))['actions']}
    for action, target in [('valid_orders', 'ec_valid_order_cnt'), ('refund_metrics', 'ec_refund_amount')]:
        assert actions[action]['effect'] == 'navigate_only' and actions[action]['target_metric'] == target
        plan = checked(client.post(API + '/preview', json=request(target)))
        assert plan['metric_id'] == target and not plan['can_trial'] and plan['sql'] is None
    assert not facts.executed and checked(client.get(API + '/runs')) == []


@pytest.mark.parametrize('metric', [BASE, DAILY])
def test_daily_amounts_use_business_day_and_one_snapshot(client, metric):
    rows = execute(client, request(metric, MONTH_END, '2026-03-08'))['result']['rows']
    assert [(r['business_date'], r['value'], r['source_rows'], r['null_values']) for r in rows] == [
        (MONTH_END, '40.00', 1, 0), (MONTH_START, '50.00', 6, 2), ('2026-03-02', '0.00', 1, 0),
        ('2026-03-03', '-5.00', 1, 0), ('2026-03-04', '7.50', 1, 0), ('2026-03-06', '9.00', 1, 0),
        ('2026-03-07', None, 1, 1), ('2026-03-08', '15.00', 1, 0),
    ]


def test_selected_day_and_hours_reconcile_down_to_order_lines(client):
    day, = execute(client, request(DAY), 'selected-day-run')['result']['rows']
    assert (day['business_date'], day['value'], day['source_rows'], day['null_values']) == (MONTH_START, '50.00', 6, 2)
    hours = execute(client, request(HOUR), 'selected-hours-run')['result']['rows']
    assert {r['business_date'] for r in hours} == {MONTH_START}
    assert [(r['business_hour'], r['value'], r['source_rows'], r['null_values']) for r in hours] == [
        ('00', '28.50', 2, 0), ('04', None, 1, 1), ('12', '25.75', 2, 1), ('23', '-4.25', 1, 0),
    ]
    assert sum(Decimal(r['value']) for r in hours if r['value'] is not None) == Decimal(day['value'])


def test_exact_cents_survive_amounts_beyond_binary_double_precision(client, facts):
    facts.rows.extend([
        ('BIG', '1', '2026-03-15 09:00:00', '9007199254740993.67', 0, SNAPSHOT),
        ('CENT', '1', '2026-03-15 09:10:00', '0.02', 0, SNAPSHOT),
    ])
    row, = execute(client, request(DAY, '2026-03-15'))['result']['rows']
    assert row['value'] == '9007199254740993.69'


def test_hourly_all_24_hours_fit_in_one_receipt(client, facts):
    facts.rows += [(f'h{h}', '1', f'2026-03-13 {h:02}:59:59', '0.01', 0, SNAPSHOT) for h in range(24)]
    rows = execute(client, request(HOUR, '2026-03-13'))['result']['rows']
    assert [(r['business_hour'], r['value']) for r in rows] == [(f'{h:02}', '0.01') for h in range(24)]


@pytest.mark.parametrize(('day', 'current', 'previous', 'rate'), [
    (MONTH_START, '50.00', '40.00', '25'),              # 前月最后一天
    ('2026-03-02', '0.00', '50.00', '-100'),          # 真零作为本日
    ('2026-03-04', '7.50', '-5.00', '-250'),          # 保留分母符号
    ('2026-03-12', '123.75', '120.00', '3.125'),       # 百分比保留小数
])
def test_day_change_uses_previous_calendar_day_in_same_snapshot(client, day, current, previous, rate):
    row, = execute(client, request(RATE, day))['result']['rows']
    assert (row['business_date'], row['current_value'], row['previous_value']) == (day, current, previous)
    assert Decimal(row['value']) == Decimal(rate) and 'comparison_reason' in row


def test_undefined_rates_preserve_both_operands_and_explain_the_reason(client):
    reasons = {}
    for day, current, previous in [
        ('2026-03-03', '-5.00', '0.00'),   # zero denominator
        ('2026-03-06', '9.00', None),      # gap after the 4th
        ('2026-03-07', None, '9.00'),      # today's amounts are all NULL
        ('2026-03-08', '15.00', None),     # yesterday exists but its amounts are all NULL
    ]:
        row, = execute(client, request(RATE, day), 'reason-' + day)['result']['rows']
        assert (row['business_date'], row['current_value'], row['previous_value'], row['value']) == (
            day, current, previous, None)
        assert isinstance(row['comparison_reason'], str) and row['comparison_reason'].strip()
        reasons[day] = row['comparison_reason']
    assert re.search(r'零|zero', reasons['2026-03-03'], re.I)
    assert re.search(r'缺|无明细|无记录|missing', reasons['2026-03-06'], re.I)
    assert re.search(r'本日|当日|current', reasons['2026-03-07'], re.I)
    assert re.search(r'前|昨|previous', reasons['2026-03-08'], re.I)
    assert len(set(reasons.values())) == 4, reasons


@pytest.mark.parametrize('metric', [BASE, DAY, DAILY, HOUR, RATE])
def test_absent_current_day_does_not_emit_a_zero_or_fall_back_to_older_snapshot(client, metric):
    result = execute(client, request(metric, '2026-03-05'))['result']
    assert result['rows'] == [] and result['data_state'] == 'no_data'


@pytest.mark.parametrize(('metric', 'bad_day'), [(DAY, MONTH_START), (DAILY, MONTH_START), (HOUR, MONTH_START),
                                                   (RATE, MONTH_START), (RATE, MONTH_END)])
def test_nonempty_unparseable_amount_blocks_receipt_on_either_side(client, facts, metric, bad_day):
    facts.rows.append(('BAD', '1', bad_day + ' 09:00:00', 'not-money', 0, SNAPSHOT))
    receipt = execute(client, request(metric), success=False)
    assert receipt['state'] == 'failed' and receipt['result'] is None
    assert receipt['error_code'] == 'invalid_values'


def test_preview_refuses_invalid_single_day_and_bounds_without_enqueuing(client, facts):
    for metric in [DAY, HOUR, RATE]:
        assert client.post(API + '/preview', json=request(metric, MONTH_END, MONTH_START)).status_code in (400, 422)
    for body in [request(DAILY, '2026-02-01', '2026-03-04'), request(DAILY, MONTH_START, MONTH_END),
                 request(DAY, partition=MONTH_END), request(HOUR, partition='9999-12-31')]:
        assert client.post(API + '/preview', json=body).status_code in (400, 422)
    preview(client, request(DAILY, '2026-02-01', '2026-03-03'))  # inclusive 31 days
    assert checked(client.get(API + '/runs')) == [] and not facts.executed


def test_trial_accepts_optional_idempotency_key_but_requires_both_preview_hashes(client, facts):
    body = request(DAY)
    plan = preview(client, body)
    without_key = {**body, 'expected_hash': plan['content_hash'], 'expected_plan_hash': plan['plan_hash']}
    for required in ['expected_hash', 'expected_plan_hash']:
        partial = {k: v for k, v in without_key.items() if k != required}
        assert client.post(API + '/query', json=partial).status_code in (400, 409, 422), required
    assert checked(client.get(API + '/runs')) == [] and not facts.executed
    queued = checked(client.post(API + '/query', json=without_key))
    assert client.app.state.ecommerce_worker.step()
    receipt = checked(client.get(API + '/runs/' + queued['id']))
    assert receipt['state'] == 'succeeded'
    assert receipt['plan']['request'] == plan['request']
    assert receipt['result']['rows'][0]['value'] == '50.00'
    assert facts.executed == [plan['sql']]


def test_hashes_bind_node_dates_snapshot_and_same_actor_same_key_is_atomic(client, facts):
    original = preview(client, request(DAY))
    def post(body):
        return client.post(API + '/query', json=body)

    body = submission(original, 'simultaneous-family-query')
    for change in [request(HOUR), request(DAY, MONTH_END), request(DAY, partition='2026-03-14')]:
        other = preview(client, change)
        assert other['plan_hash'] != original['plan_hash']
        mixed = submission(other, 'mixed-preview-family') | {'expected_plan_hash': original['plan_hash']}
        assert post(mixed).status_code == 409
    assert post(body | {'expected_hash': 'f' * 64}).status_code == 409
    assert checked(client.get(API + '/runs')) == [] and not facts.executed

    barrier = Barrier(3)

    def submit_once(_):
        barrier.wait(timeout=10)
        return checked(post(body))['id']

    with ThreadPoolExecutor(max_workers=3) as pool:
        ids = list(pool.map(submit_once, range(3)))
    key, = set(ids)
    assert [r['id'] for r in checked(client.get(API + '/runs'))] == [key]
    other = preview(client, request(RATE))
    assert post(submission(other, body['idempotency_key'])).status_code == 409
    assert client.app.state.ecommerce_worker.step()
    assert checked(client.get(API + '/runs/' + key))['state'] == 'succeeded'
    assert checked(post(body))['id'] == key
    assert not client.app.state.ecommerce_worker.step() and facts.executed == [original['sql']]


def test_roles_domain_and_identity_scope_apply_to_family_submissions(client, facts):
    body = request(HOUR)
    submission_body = submission(preview(client, body), 'different-account-same-key')
    admin_run = checked(client.post(API + '/query', json=submission_body))
    for role, groups in [('reader', ['team']), ('agent', ['team']), ('reviewer', []), ('reviewer', ['team'])]:
        member = {'username': role + ('-ec' if groups else '-outside'), 'password': 'family-test-password'}
        checked(client.post('/api/users', json=member | {'role': role, 'groups': groups}))
        session = TestClient(client.app, headers=ORIGIN)
        try:
            assert session.get(API + '/catalog?include_family=true').status_code == 401
            checked(session.post('/api/login', json=member))
            assert session.get(API + '/catalog?include_family=true').status_code == (200 if groups else 403)
            assert session.post(API + '/preview', json=body).status_code == (200 if groups else 403)
            submitted = session.post(API + '/query', json=submission_body)
            if role == 'reviewer' and groups:
                assert checked(submitted)['id'] != admin_run['id']
            else:
                assert submitted.status_code == 403
                assert session.get(API + '/runs/' + admin_run['id']).status_code in (403, 404)
        finally:
            session.close()
    assert len(checked(client.get(API + '/runs'))) == 1 and not facts.executed


def test_family_binds_base_release_and_stale_generation_blocks_queued_work_and_replay(client, facts):
    release = activated(client)
    released = checked(client.get(SEMANTIC + '/releases/' + release['id']))
    records = {r['id']: r for r in released['records']}
    assert FAMILY.intersection(records) == {BASE} and records[BASE]['metric']['content_hash'] == BASE_HASH
    binding = preview(client, request(BASE))['semantic_binding']
    assert binding['release_id'] == release['id'] and binding['metric_id'] == BASE
    assert binding['metric_hash'] == BASE_HASH
    for metric in [DAY, DAILY, HOUR, RATE]:
        assert preview(client, request(metric))['semantic_binding'] == binding

    # An older ecommerce client only sent expected_hash for the atomic metric.
    old = checked(client.post(API + '/query', json=request(BASE) | {'expected_hash': BASE_HASH}))
    # Pre-family persisted plans did not contain plan_hash. Seed that historical shape
    # in the isolated SQLite store and exercise the real worker and public receipt.
    legacy_plan = checked(client.get(API + '/runs/' + old['id']))['plan']
    legacy_plan.pop('plan_hash')
    with client.app.state.store.transaction() as db:
        db.execute('UPDATE kp_ec_runs SET plan=? WHERE id=?', (json.dumps(legacy_plan), old['id']))
    assert client.app.state.ecommerce_worker.step()
    legacy = checked(client.get(API + '/runs/' + old['id']))
    assert legacy['plan'] == legacy_plan
    assert legacy['result']['rows'][0]['value'] == '50.00' and legacy['plan']['semantic_binding'] == binding
    complete = execute(client, request(HOUR), 'completed-before-switch')
    stale = submission(preview(client, request(RATE)), 'queued-before-switch')
    queued = checked(client.post(API + '/query', json=stale))
    old_calls = list(facts.executed)
    switch(client, release, binding['generation'])
    assert client.post(API + '/query', json=stale).status_code == 409
    assert client.app.state.ecommerce_worker.step()
    for row in [old, complete, queued]:
        assert client.get(API + '/runs/' + row['id']).status_code == 409
    assert {r['state'] for r in checked(client.get(API + '/runs'))} == {'stale'}
    assert facts.executed == old_calls
    fresh = execute(client, request(RATE), 'fresh-generation')
    assert fresh['plan']['semantic_binding']['generation'] == binding['generation'] + 1


@pytest.mark.skipif(os.getenv('ZHOSS_RUN_BROWSER') != '1', reason='opt-in isolated Chromium integration')
def test_browser_family_trial_and_persisted_receipts(app, facts):
    worker = app.state.ecommerce_worker
    with serve(app) as base:
        worker.thread.start()
        try:
            run_browser('ui-gmv-family.cjs', base, timeout=165)
        finally:
            worker.stop.set()
            worker.thread.join(10)
    assert not worker.thread.is_alive()
    assert not facts.errors and len(facts.executed) == 6
