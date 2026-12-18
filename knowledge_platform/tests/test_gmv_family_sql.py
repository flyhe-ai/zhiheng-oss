"""Compiler bounds and numeric receipt checks without a warehouse connection."""
import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import Mock

import duckdb
import pytest

from kgsp.ecommerce_worker import result_receipt
from kgsp.gmv_family import compile_family_sql, family_nodes
from kgsp.kb.service import Problem
from kgsp.warehouse import SparkWarehouse, WarehouseError


BASE = 'ec_gmv'
DAY = 'ec_gmv_selected_day'
DAILY = 'ec_gmv_daily'
HOUR = 'ec_gmv_hourly'
RATE = 'ec_gmv_day_change_rate'
TARGET = date(2024, 3, 1)
SNAPSHOT = date(2024, 3, 2)


def plan(metric):
    return {'request': {'metric_id': metric, 'start': TARGET.isoformat(), 'end': TARGET.isoformat()},
            'unit': '%' if metric == RATE else '元', 'timezone': 'Asia/Shanghai'}


def amount_row(**changes):
    return {'business_date': TARGET.isoformat(), 'value': Decimal('0.00'),
            'source_rows': 1, 'null_values': 0, 'invalid_values': 0, **changes}


def rate_row(**changes):
    return amount_row(**{'current_value': Decimal('0.00'), 'previous_value': Decimal('7.99'),
                         'value': Decimal('-100'), 'comparison_reason': None,
                         'previous_source_rows': 1, 'previous_null_values': 0, **changes})


def test_family_order_contract_and_trial_gate():
    base = {'id': BASE, 'label': '电商GMV', 'definition': '已确认定义', 'unit': '元', 'can_trial': False}
    original = base.copy()
    nodes = family_nodes(base)
    assert base == original
    assert [(n['id'], n['kind'], n['depends_on'], n['grain'], n['window'], n['unit']) for n in nodes] == [
        (BASE, 'atomic', [], 'day', 'range', '元'), (DAY, 'derived', [BASE], 'day', 'single_day', '元'),
        (DAILY, 'derived', [BASE], 'day', 'range', '元'), (HOUR, 'derived', [BASE], 'hour', 'single_day', '元'),
        (RATE, 'composite', [DAY], 'day', 'single_day', '%')]
    assert all(n['label'] and n['description'] and n['formula'] and not n['can_trial'] for n in nodes)
    assert nodes[0]['description'] == base['definition']
    assert all(n['can_trial'] for n in family_nodes(base | {'can_trial': True}))


@pytest.mark.parametrize('metric,start,end,partition', [
    (BASE, TARGET, TARGET, SNAPSHOT), ('ec_refund_amount', TARGET, TARGET, SNAPSHOT),
    (DAY, TARGET.isoformat(), TARGET, SNAPSHOT), (DAY, TARGET, TARGET, date.max),
    (DAY, TARGET - timedelta(days=1), TARGET, SNAPSHOT),
    (HOUR, TARGET - timedelta(days=1), TARGET, SNAPSHOT),
    (RATE, TARGET - timedelta(days=1), TARGET, SNAPSHOT), (RATE, date.min, date.min, SNAPSHOT),
    (DAILY, SNAPSHOT, TARGET, SNAPSHOT), (DAILY, TARGET, SNAPSHOT, TARGET),
    (DAILY, TARGET - timedelta(days=31), TARGET, SNAPSHOT),
])
def test_compiler_rejects_unknown_nodes_and_bad_windows(metric, start, end, partition):
    with pytest.raises(Problem):
        compile_family_sql(metric, start, end, partition)


@pytest.mark.parametrize('metric, days, limit', [(DAY, 1, 1), (DAILY, 31, 31), (HOUR, 1, 24), (RATE, 1, 1)])
def test_compiled_templates_pass_the_existing_spark_boundary(metric, days, limit):
    sql = compile_family_sql(metric, TARGET - timedelta(days=days - 1), TARGET, SNAPSHOT)
    SparkWarehouse.check_sql(sql)
    assert sql.startswith('SELECT ') and sql.endswith(f'LIMIT {limit}')
    assert sql.count("data_dt = '2024-03-02'") == sql.count('dws_ec.dws_trade_order_detail') == 1
    assert 'order_create_type <> 10' in sql and 'TRY_CAST(order_amt AS DECIMAL(38, 2))' in sql
    if metric == RATE:
        assert "BETWEEN '2024-02-29' AND '2024-03-01'" in sql


@pytest.mark.parametrize(('feb_amount', 'march_amount', 'expected'), [
    ('128.00', '128.01', '0.007813'), ('128.00', '127.99', '-0.007813'),
    ('123456789012345678901234567890123456.78', '0.00', '-100.000000'),
    ('-991234567890123456789012345678901234.56', '991234567890123456789012345678901234.56', '-200.000000')])
def test_rate_precision_and_separate_daily_counts(feb_amount, march_amount, expected):
    # ±0.01 on 128.00 is ±0.0078125%; a large base must still give -100% on a zero day.
    sql = compile_family_sql(RATE, TARGET, TARGET, SNAPSHOT)
    with duckdb.connect(config={'enable_external_access': False}) as db:
        db.execute('CREATE SCHEMA dws_ec')
        db.execute('''CREATE TABLE dws_ec.dws_trade_order_detail
            (order_time TIMESTAMP, order_amt VARCHAR, order_create_type INT, data_dt DATE)''')
        db.executemany('INSERT INTO dws_ec.dws_trade_order_detail VALUES (?, ?, ?, ?)', [
            ('2024-02-29 03:00:00', feb_amount, 1, SNAPSHOT), ('2024-02-29 23:59:59', None, 1, SNAPSHOT),
            ('2024-03-01 00:00:00', march_amount, 0, SNAPSHOT)])
        result = db.execute(sql)
        row = dict(zip([c[0] for c in result.description], result.fetchone(), strict=True))
    receipt = result_receipt([row], plan(RATE))
    assert receipt['rows'] == [{'business_date': '2024-03-01', 'value': expected,
                                'current_value': march_amount, 'previous_value': feb_amount, 'comparison_reason': None,
                                'source_rows': 1, 'null_values': 0, 'previous_source_rows': 2, 'previous_null_values': 1}]
    assert receipt['warnings']


def test_receipt_preserves_all_38_digits_and_recomputes_without_default_context_truncation():
    # Both operands exceed Python Decimal's default arithmetic precision.
    value = '123456789012345678901234567890123456.78'
    current = Decimal(value)
    receipt = result_receipt([amount_row(value=current)], plan(DAY))
    assert receipt['rows'][0]['value'] == value
    row = rate_row(current_value=current, previous_value=current, value=Decimal('0'))
    assert result_receipt([row], plan(RATE))['rows'][0]['value'] == '0.000000'


@pytest.mark.parametrize('field,value,code', [
    ('value', 15.5, 'invalid_precision'), ('value', True, 'invalid_precision'),
    ('value', Decimal('1.001'), 'invalid_precision'), ('value', '1e36', 'invalid_precision'),
    ('value', Decimal('NaN'), 'invalid_values'), ('value', 'Infinity', 'invalid_values'),
    ('value', None, 'invalid_result'), ('source_rows', 0, 'invalid_result'), ('null_values', 2, 'invalid_result'),
    ('source_rows', Decimal('1.5'), 'invalid_result'), ('invalid_values', -1, 'invalid_result'),
    ('invalid_values', 1, 'invalid_values'), ('business_date', '20240301', 'invalid_result'),
])
def test_worker_rejects_inconsistent_amounts_counts_and_dates(field, value, code):
    with pytest.raises(WarehouseError) as exc:
        result_receipt([amount_row(**{field: value})], plan(DAY))
    assert exc.value.code == code


@pytest.mark.parametrize('hour', ['0', '24', '-1', '２３', None, 23])
def test_worker_requires_a_canonical_hour(hour):
    with pytest.raises(WarehouseError, match='小时'):
        result_receipt([amount_row(business_hour=hour)], plan(HOUR))


def test_worker_rejects_duplicate_date_hours_and_excess_rows():
    hours = [amount_row(business_hour=f'{h:02}') for h in range(24)]
    assert len(result_receipt(hours, plan(HOUR))['rows']) == 24
    with pytest.raises(WarehouseError, match='重复'):
        result_receipt([hours[12], hours[0], hours[12]], plan(HOUR))
    with pytest.raises(WarehouseError) as exc:
        result_receipt(hours + hours[:1], plan(HOUR))
    assert exc.value.code == 'too_many_rows'
    with pytest.raises(WarehouseError, match='重复'):
        result_receipt(hours[:2], plan(DAILY))


@pytest.mark.parametrize('change,code', [
    ({'value': -100.0}, 'invalid_precision'), ({'current_value': 0.0}, 'invalid_precision'),
    ({'previous_value': float('nan')}, 'invalid_precision'), ({'current_value': '0.001'}, 'invalid_precision'),
    ({'previous_value': '7.991'}, 'invalid_precision'), ({'value': '0.0000001'}, 'invalid_precision'),
    ({'value': '-0.000000'}, 'invalid_result'), ({'previous_value': '0.00'}, 'invalid_result'),
    ({'current_value': None}, 'invalid_result'), ({'previous_null_values': 1}, 'invalid_result'),
    ({'previous_source_rows': 0}, 'invalid_result'), ({'comparison_reason': '无前日'}, 'invalid_result'),
    ({'value': None}, 'invalid_result'),
])
def test_worker_checks_both_operands_null_reason_and_the_rate(change, code):
    with pytest.raises(WarehouseError) as exc:
        result_receipt([rate_row(**change)], plan(RATE))
    assert exc.value.code == code


@pytest.mark.parametrize('activate_before', [True, False], ids=['before-dispatch', 'before-receipt'])
@pytest.mark.parametrize('metric,legacy', [(DAY, False), (BASE, True)], ids=['family', 'legacy-unhashed-base'])
def test_worker_rechecks_first_activation_without_changing_the_saved_request(tmp_path, metric, legacy, activate_before):
    from kgsp.ecommerce import Ecommerce
    from kgsp.ecommerce_worker import EcommerceWorker
    from kgsp.store import initialize
    from kgsp.kb.auth import create_user, principal

    store = initialize(tmp_path)
    with store.transaction() as db:
        actor_id = create_user(db, 'gmv-reviewer', 'fixture-user-password', role='reviewer')
    actor = principal(store.one('SELECT * FROM users WHERE id=?', (actor_id,)))
    service = Ecommerce(store)
    service.semantic = Mock()
    service.semantic.registry.status.return_value = {'active_release': None, 'generation': 0}
    request = plan(metric)['request'] | {'partition': SNAPSHOT.isoformat()}
    preview = service.preview(request, actor)
    assert 'semantic_binding' not in preview
    run_id = service.enqueue(request | {'expected_hash': preview['content_hash'], 'expected_plan_hash': preview['plan_hash'],
                                        'idempotency_key': 'first-activation'}, actor)['id']
    if legacy:
        # Atomic jobs persisted by the original compiler predate plan_hash.
        saved = json.loads(store.one('SELECT plan FROM kp_ec_runs WHERE id=?', (run_id,))['plan'])
        saved.pop('plan_hash')
        with store.transaction() as db:
            db.execute('UPDATE kp_ec_runs SET plan=? WHERE id=?', (json.dumps(saved), run_id))

    def activate():
        service.semantic.registry.status.return_value = {'active_release': 'test-release', 'generation': 1}
        service.semantic.binding.return_value = {
            'metric_id': BASE, 'metric_hash': preview.get('base_content_hash', preview['content_hash']),
            'release_id': 'test-release', 'generation': 1, 'queryable': True}

    warehouse = Mock(spec=SparkWarehouse)

    def query(sql, cancelled):
        assert sql == preview['sql'] and not cancelled()
        activate()
        return [amount_row()]

    warehouse.execute.side_effect = query
    if activate_before:
        activate()
    assert EcommerceWorker(service, warehouse).step()
    run = store.one('SELECT plan, state, error_code, result FROM kp_ec_runs WHERE id=?', (run_id,))
    assert json.loads(run['plan'])['request'] == request
    assert (run['state'], run['error_code'], run['result']) == ('failed', 'source_or_permission_changed', None)
    assert warehouse.execute.call_count == (0 if activate_before else 1)
