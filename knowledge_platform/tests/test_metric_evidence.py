from kgsp.metric_evidence import extract_metric_evidence


def by_key(facts):
    return {fact['key']: fact for fact in facts}


def test_native_sql_facts_distinguish_absent_filter_from_unknown_time_grain():
    facts = by_key(extract_metric_evidence(
        {'type': 'native', 'native': {'query': 'SELECT SUM(b.num) AS metric FROM dws_ec.dws_trade_order_detail b'}},
        {'tables': ['dws_ec.dws_trade_order_detail']}, 'SUM(b.num)'))

    assert facts['source_tables']['value'] == 'dws_ec.dws_trade_order_detail'
    assert facts['measure_field']['value'] == 'b.num'
    assert facts['aggregation']['value'] == 'SUM'
    assert facts['filters']['status'] == 'not_found'
    assert facts['event_time']['status'] == 'unknown'
    assert facts['grain']['status'] == 'unknown'


def test_native_sql_facts_extract_filter_and_daily_time_dimension():
    facts = by_key(extract_metric_evidence(
        {'type': 'native', 'native': {'query': "SELECT SUM(b.num) metric, date_trunc('DAY', b.order_time) day FROM dws_ec.dws_trade_order_detail b WHERE b.order_create_type <> 10 GROUP BY date_trunc('DAY', b.order_time)"}},
        {'tables': ['dws_ec.dws_trade_order_detail']}, 'SUM(b.num)'))

    assert 'b.order_create_type <> 10' in facts['filters']['value']
    assert facts['event_time']['value'].startswith('order_time')
    assert facts['grain']['status'] == 'unknown'
    assert 'DAY' in facts['grain']['value']


def test_template_filters_are_not_claimed_as_resolved():
    facts = by_key(extract_metric_evidence(
        {'type': 'native', 'native': {'query': "SELECT SUM(amount) FROM dws_ec.orders [[WHERE {{status}} = 'paid']]"}},
        {'tables': ['dws_ec.orders']}, 'SUM(amount)'))

    assert facts['filters']['status'] == 'unknown'
    assert '运行时取值未解析' in facts['filters']['value']


def test_nested_native_sql_resolves_ordinal_grouping_and_inner_filters():
    sql = """SELECT
      CASE WHEN month(date(b.dt)) = month(date_add('day', -1, now())) THEN '本月' ELSE '上月' END AS 月,
      day(date(b.dt)) AS 日,
      sum(b.num) GMV
    FROM (
      SELECT date_format(order_time, '%Y-%m-%d') AS dt,
        SUM(cast(order_amt AS double)) AS num
      FROM dws_ec.dws_trade_order_detail
      WHERE date_format(order_time, '%Y-%m') >= '2026-10'
        AND data_dt = '2026-11-24'
        AND DATE_FORMAT(order_time, '%Y-%m-%d') < '2026-11-25'
      GROUP BY 1
    ) b
    GROUP BY 1,2"""
    facts = by_key(extract_metric_evidence(
        {'type': 'native', 'native': {'query': sql}},
        {'tables': ['dws_ec.dws_trade_order_detail']}, 'SUM(b.num)'))

    assert '来源 WHERE：' in facts['filters']['value']
    assert 'data_dt' in facts['filters']['value']
    assert facts['event_time']['value'].startswith('order_time')
    assert '月' in facts['grain']['value'] and '日' in facts['grain']['value']
    assert 'dt' not in facts['grain']['value']
    assert 'data_dt' not in facts['event_time']['value']
    assert '1、2' not in facts['grain']['value']
