"""Frozen evidence, selected projections, source permissions and compatibility at the API."""
import json

import pytest

from kgsp.metric_evidence import extract_filter_analysis
from test_metric_governance import (
    GOVERNANCE, action_body, approve_candidate, checked, client, code_variants,
    directory, import_code, item_url, metabase_source, scan_card,
)


def rules(analysis, kind):
    return [r for r in analysis['rules'] if r['kind'] == kind]


OPTION = "[[AND ({{tenant_id}} IS NULL OR tenant_id={{tenant_id}} OR {{tenant_id}}='全部')]]"
PAID = "CASE WHEN o.paid_at IS NOT NULL AND o.paid_at<=DATE_ADD(UTC_TIMESTAMP(), INTERVAL 8 HOUR) THEN 1 ELSE 0 END"
VALID = 'CASE WHEN paid=1 AND total_amount>refunded_amount THEN 1 ELSE 0 END'
FROZEN_SQL = f"""
WITH orders AS (
    SELECT id,tenant_id,paid_at,total_amount FROM realtime.orders
    WHERE is_deleted=FALSE AND created_at BETWEEN :start AND :end {OPTION}
), refund_rows AS (
    SELECT order_id,tenant_id,amount FROM realtime.refunds
    WHERE is_deleted=FALSE {OPTION} AND status IN ('refunded','succeeded')
), refund_totals AS (
    SELECT tenant_id,order_id,SUM(CAST(amount AS BIGINT)) AS refunded_amount
    FROM refund_rows GROUP BY tenant_id,order_id
), facts AS (
    SELECT o.id,o.total_amount,{PAID} AS paid, COALESCE(r.refunded_amount,0) AS refunded_amount
    FROM orders o LEFT JOIN refund_totals r ON o.tenant_id=r.tenant_id AND o.id=r.order_id
)
SELECT COUNT(*) AS submitted, SUM(CASE WHEN sibling_flag THEN 1 ELSE 0 END) AS other,
       SUM(paid) AS paid_orders, SUM({VALID}) AS valid FROM facts"""


def test_selected_aggregate_traces_definitions_and_preserves_each_source_template():
    value = extract_filter_analysis(source_sql=FROZEN_SQL, measure=f'SUM({VALID})', name='valid')
    assert value['status'] == 'partial'
    assert [r['expression'] for r in rules(value, 'metric')] == [VALID]
    assert {r['expression'] for r in rules(value, 'definition')} == {
        'paid = ' + PAID, 'refunded_amount = COALESCE(r.refunded_amount,0)',
        'refunded_amount = SUM(CAST(amount AS BIGINT))'}
    where = rules(value, 'where')
    assert any(r['expression'] == 'created_at BETWEEN :start AND :end' and 'realtime.orders' in r['scope'] for r in where)
    assert any(r['expression'] == "status IN ('refunded','succeeded')" and 'realtime.refunds' in r['scope'] for r in where)
    assert all('[[' not in r['expression'] and 'sibling_flag' not in r['expression'] for r in where)
    params = [r for r in rules(value, 'parameter') if r.get('optional')]
    assert len(params) == 2 and all(r['expression'] == OPTION for r in params)
    join, = rules(value, 'join')
    assert 'LEFT JOIN' in join['scope'] and join['expression'] == 'o.tenant_id=r.tenant_id AND o.id=r.order_id'
    submitted = extract_filter_analysis(source_sql=FROZEN_SQL, measure='COUNT(*)')
    assert not rules(submitted, 'metric') and not rules(submitted, 'definition')
    paid = extract_filter_analysis(source_sql=FROZEN_SQL, measure='SUM(paid)')
    assert [r['expression'] for r in rules(paid, 'definition')] == ['paid = ' + PAID]


def test_sql_expressions_are_source_text_including_date_functions_nulls_and_quoted_and():
    day = "order_time >= substr(DATE_SUB(now(),INTERVAL 1 DAY),1,10)"
    partition = "data_dt = to_char(date_add('day', -1, now()),'yyyy-mm-dd')"
    nullable = "(root_order_no is null OR note='A AND B')"
    query = f'SELECT SUM(fee) n FROM sales WHERE {day} AND {partition} AND {nullable}'
    r = extract_filter_analysis(source_sql=query, measure='n')
    assert r['status'] == 'found'
    assert [v['expression'] for v in rules(r, 'where')] == [day, partition, nullable]


@pytest.mark.parametrize('clause', ["x=1 [[OR y IS NULL]]", "x=1 [[AND b=2 OR c IS NULL]]",
                                    "(x=1 OR [[{{enabled}}]]) AND y BETWEEN 1 AND 3"])
def test_optional_or_keeps_full_frozen_boolean_expression(clause):
    r = extract_filter_analysis(source_sql='SELECT COUNT(*) n FROM t WHERE ' + clause, measure='n')
    assert [e['expression'] for e in rules(r, 'where')] == [clause]
    assert r['status'] == 'partial' and any('完整原文' in n for n in r['notes'])


def test_filter_having_qualify_union_and_unused_scopes():
    query = """WITH unused AS (SELECT x FROM unrelated WHERE hidden=1)
    SELECT SUM(x) FILTER (WHERE valid IS NOT NULL) AS n, SUM(IF(secret,x,0)) AS sibling
    FROM a WHERE flag=1 GROUP BY k HAVING SUM(x)>0 QUALIFY ROW_NUMBER() OVER (ORDER BY k)=1
    UNION ALL SELECT SUM(CASE WHEN enabled THEN y END) AS different_name, SUM(IF(hidden,y,0)) AS other
    FROM b WHERE flag=2 GROUP BY k"""
    value = extract_filter_analysis(source_sql=query, name='n', measure='SUM(x) FILTER (WHERE valid IS NOT NULL)')
    assert value['status'] == 'found'
    assert {r['expression'] for r in rules(value, 'metric')} == {
        'SUM(x) FILTER (WHERE valid IS NOT NULL)', 'CASE WHEN enabled THEN y END'}
    assert {e['expression'] for e in rules(value, 'where')} == {'flag=1', 'flag=2'}
    assert rules(value, 'having')[0]['expression'] == 'SUM(x)>0'
    assert rules(value, 'qualify')[0]['expression'] == 'ROW_NUMBER() OVER (ORDER BY k)=1'
    assert 'hidden' not in str(value) and 'secret' not in str(value)


def test_none_unknown_and_partial_have_distinct_evidence():
    assert extract_filter_analysis(source_sql='SELECT COUNT(*) n FROM t', measure='n') == {'status': 'none', 'rules': []}
    assert extract_filter_analysis(source_sql='SELECT ((', measure='no_match')['status'] == 'unknown'
    assert extract_filter_analysis(measure='COUNT(*)', filters=[])['status'] == 'unknown'
    value = extract_filter_analysis(measure='COUNT(*)', filters=['is_valid = 1'])
    assert value['status'] == 'partial' and rules(value, 'where')[0]['expression'] == 'is_valid = 1'
    missing = extract_filter_analysis(source_sql="SELECT SUM(CASE WHEN wrong THEN 1 END) x FROM t WHERE a=1",
                                      measure='other')
    assert missing['status'] == 'partial' and not rules(missing, 'metric')


@pytest.mark.parametrize(('measure', 'kind'), [
    ('COUNT(CASE WHEN flag=1 THEN 1 ELSE 0 END)', 'definition'),
    ('SUM(CASE WHEN flag=1 THEN amount ELSE -amount END)', 'definition'),
    ('SUM(CASE WHEN flag=1 THEN 0 ELSE 0 END)', 'definition'),
    ('SUM(CASE WHEN flag=1 THEN amount ELSE 0 END)', 'metric'),
    ('SUM(CASE WHEN flag=1 THEN amount ELSE NULL END)', 'metric'),
    ('COUNT(DISTINCT CASE WHEN flag=1 THEN id ELSE NULL END)', 'metric'),
    ('COUNT_IF(flag=1)', 'metric'),
])
def test_inclusion_predicate_requires_a_neutral_aggregate_branch(measure, kind):
    result = extract_filter_analysis(source_sql=f'SELECT {measure} AS total FROM t', measure='total')
    assert result['status'] == 'found'
    only, = result['rules']
    assert only['kind'] == kind and only['expression'] in measure and 'flag=1' in only['expression']


def test_modern_and_legacy_mbql_bind_only_selected_conditional_aggregate():
    amt = ['field', {}, 17]
    flag = ['field', {}, 'deleted_at']
    agg = ['sum-where', {'name': '有效'}, amt, ['or', {}, ['is-null', {}, flag], ['>', {}, amt, 0]]]
    other = ['count-where', {}, ['=', {}, ['field', {}, 'sibling'], 1]]
    stage = {'source-table': 9, 'aggregation': [other, agg], 'filters': [['>=', {}, amt, 5]]}
    for query in [{'lib/type': 'mbql/query', 'stages': [stage]}, {'type': 'query', 'query': stage}]:
        value = extract_filter_analysis(dataset_query=query, measure=agg, fields=[{'field_id': 17, 'field': 'amount', 'table': 't'}])
        assert value['status'] == 'found'
        assert rules(value, 'metric')[0]['expression'] == '(deleted_at IS NULL OR t.amount > 0)'
        assert rules(value, 'where')[0]['expression'] == 't.amount >= 5'
        assert 'sibling' not in str(value)
    unknown = extract_filter_analysis(dataset_query={'type': 'query', 'query': {'source-card': 42, 'aggregation': [['metric', 7]]}},
                                      measure=['metric', 7])
    assert unknown['status'] == 'unknown'
    partial = extract_filter_analysis(dataset_query={'type': 'query', 'query': stage | {'filter': ['unhandled', 1]}},
                                      measure=agg)
    assert partial['status'] == 'partial'


def test_read_old_snapshot_uses_only_its_frozen_sql_and_parse_follows_source_acl(client, metabase_source, monkeypatch):
    source_id, card = metabase_source
    original_sql = 'SELECT SUM(CASE WHEN old_flag IS NULL THEN amount ELSE 0 END) n FROM dws_ec.sales WHERE frozen=1'
    card['dataset_query']['native']['query'] = original_sql
    scan_card(client, source_id, 'filter-scan-first')
    batch = {'source_id': source_id, 'include_code_metrics': False, 'idempotency_key': 'filter-card-import'}
    checked(client.post(GOVERNANCE + '/import', json=batch))
    row, = checked(client.get(GOVERNANCE))['items']
    assert 'filter_analysis' not in row
    root = item_url(row)
    first = checked(client.get(root))
    approved = approve_candidate(client, first)
    online = checked(client.post(root + '/publish', json=action_body(approved, '冻结证据')))
    store = client.app.state.store
    sql = 'SELECT snapshot,content_hash FROM kp_metric_directory_releases WHERE item_id=? ORDER BY version'
    frozen = store.rows(sql, (row['id'],))
    assert 'filter_analysis' not in json.loads(frozen[0]['snapshot'])
    assert directory(client)[row['id']]['filter_analysis'] == first['filter_analysis']
    card['dataset_query']['native']['query'] = 'SELECT SUM(CASE WHEN changed THEN amount ELSE 0 END) n FROM dws_ec.sales WHERE live=2'
    scan_card(client, source_id, 'filter-scan-second')
    checked(client.post(GOVERNANCE + '/import', json=batch))
    fresh = checked(client.get(root))
    assert 'changed' in str(fresh['filter_analysis']) and fresh['content_hash'] != online['content_hash']
    old = directory(client)[row['id']]
    assert old['source_changed'] and old['source_sql'] == original_sql
    assert old['filter_analysis'] == first['filter_analysis'] and old['filters'] == []
    assert store.rows(sql, (row['id'],)) == frozen
    def unexpected(**kwargs):
        pytest.fail('compact queues and hidden snapshots must not parse filter evidence')
    monkeypatch.setattr('kgsp.metric_governance.extract_filter_analysis', unexpected)
    assert 'filter_analysis' not in checked(client.get(GOVERNANCE, params={'compact': True}))['items'][0]
    checked(client.patch('/api/ingestion/sources/' + source_id, json={
        'enabled': True, 'groups': ['other'], 'schedule_enabled': False, 'interval_seconds': 3600}))
    assert row['id'] not in directory(client) and client.get(root).status_code == 404


def test_unreleased_and_reimported_code_never_borrow_a_different_hash(client, code_variants, tmp_path):
    item = code_variants[0]
    path = tmp_path / 'warehouse' / 'DWS_EC' / 'a.sql'
    baseline = path.read_text()
    root = item_url(item)
    path.write_text(baseline + ' WHERE hidden=11')
    assert checked(client.get(root))['filter_analysis']['status'] == 'unknown'
    path.write_text(baseline + ' WHERE active=1')
    import_code(client)
    reviewed = approve_candidate(client, checked(client.get(root)))
    checked(client.post(root + '/publish', json=action_body(reviewed, '冻结该版')))
    path.write_text(baseline + ' WHERE active=2')
    import_code(client)
    current = checked(client.get(root))
    assert current['content_hash'] != reviewed['content_hash'] and rules(current['filter_analysis'], 'where')[0]['expression'] == 'active=2'
    path.write_text(baseline + ' WHERE active=3')
    assert checked(client.get(root))['filter_analysis']['status'] == 'unknown'
    assert rules(directory(client)[item['id']]['filter_analysis'], 'where')[0]['expression'] == 'active=1'
