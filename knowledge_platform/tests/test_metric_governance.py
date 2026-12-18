"""Metric governance acceptance tests for code and Metabase sources."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event

import httpx
import pytest
from fastapi.testclient import TestClient

from kgsp.source_connectors import IntegrationCredentials, collect
from kgsp.app import create_app


GOVERNANCE = '/api/semantic/v1/metric-governance'
DIRECTORY = '/api/ecommerce/catalog?include_directory=true'


def isolated_app(home):
    return create_app(home, run_workers=False, model_keyring=False,
                      integration_credentials=IntegrationCredentials(home, backend=False))


@pytest.fixture
def client(tmp_path):
    with TestClient(isolated_app(tmp_path / 'home'), headers={'Origin': 'http://testserver'}) as value:
        assert value.post('/api/setup', json={'username': 'governance-admin', 'password': 'governance-test-password'}).status_code == 200
        yield value


def directory_response(request, values):
    path = request.url.path
    if path == '/api/card':
        data = [v for k,v in values.items() if k.startswith('/api/card/')]
    elif path.endswith('/items'):
        data = []
    elif path.endswith('/dashboards'):
        card_id = int(path.split('/')[3])
        data = [{'id':v['id']} for k,v in values.items() if k.startswith('/api/dashboard/')
                and any(slot['card_id'] == card_id for slot in v['dashcards'])]
    else:
        data = values[path]
    return httpx.Response(200, json=data)


def test_dashboard_discovery_collects_all_recent_cards_and_deduplicates_dashboards():
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(days=4)).isoformat().replace('+00:00', 'Z')
    old = (now - timedelta(days=400)).isoformat().replace('+00:00', 'Z')

    def serve(request):
        values = {
            '/api/dashboard': [
                {'id': 10, 'name': '经营看板', 'last_viewed_at': recent, 'archived': False},
                {'id': 11, 'name': '复用看板', 'last_viewed_at': old, 'archived': False},
            ],
            '/api/dashboard/10': {'id': 10, 'name': '经营看板', 'last_viewed_at': recent,
                'dashcards': [{'id': 100, 'card_id': 42}, {'id': 101, 'card_id': 43}]},
            '/api/dashboard/11': {'id': 11, 'name': '复用看板', 'last_viewed_at': old,
                'dashcards': [{'id': 110, 'card_id': 42}]},
            '/api/card/42': {'id': 42, 'name': 'GMV', 'last_used_at': None, 'updated_at': recent,
                'view_count': 7, 'database_id': 3, 'dataset_query': {'type': 'native', 'native': {
                    'query': 'SELECT SUM(order_amt) FROM dws_ec.dws_trade_order_detail'}}},
            '/api/card/43': {'id': 43, 'name': '退款金额', 'last_used_at': recent, 'updated_at': recent,
                'view_count': 3, 'database_id': 3, 'dataset_query': {'type': 'native', 'native': {
                    'query': "SELECT SUM(amount) FROM dwd_ec.refunds WHERE status='succeeded'"}},
            },
        }
        return directory_response(request, values)

    items = collect('metabase', {
        'base_url': 'https://metabase.example',
        'dashboard_discovery': True,
        'recent_days': 90,
    }, None, 'synthetic-key', httpx.MockTransport(serve))

    cards = {item.key: item for item in items if item.key.startswith('card-')}
    dashboards = {item.key: item for item in items if item.key.startswith('dashboard-')}
    assert set(cards) == {'card-42.json', 'card-43.json'}
    assert set(dashboards) == {'dashboard-10.json', 'dashboard-11.json'}
    card42 = next(item for item in cards.values() if item.key == 'card-42.json')
    card42_json = __import__('json').loads(card42.raw)
    assert card42_json['usage']['recent_usage'] is True
    dashboard_evidence = [e for e in card42_json['usage']['evidence'] if e['kind'] == 'dashboard_last_viewed_at']
    assert {e['dashboard_id'] for e in dashboard_evidence} == {10, 11}
    assert {e['recent'] for e in dashboard_evidence} == {True, False}
    assert card42_json['usage']['dashboard_ids'] == [10, 11]
    assert {ref['dashboard_id'] for ref in card42_json['dashboard_refs']} == {10, 11}


def test_metric_governance_import_exposes_code_and_metabase_candidates_as_pending_review(client):
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(days=4)).isoformat().replace('+00:00', 'Z')
    stale = (now - timedelta(days=400)).isoformat().replace('+00:00', 'Z')
    metric_sql = 'SELECT SUM(order_amt) FROM ods_ec_saas.orders'

    def serve(request):
        values = {
            '/api/dashboard': [
                {'id': 10, 'name': '近期经营看板', 'last_viewed_at': recent, 'archived': False},
                {'id': 11, 'name': '历史复用看板', 'last_viewed_at': stale, 'archived': False},
                {'id': 12, 'name': '未记录浏览时间的看板', 'last_viewed_at': None, 'archived': False},
            ],
            '/api/dashboard/10': {'id': 10, 'name': '近期经营看板', 'last_viewed_at': recent,
                'dashcards': [{'id': 100, 'card_id': 42}]},
            '/api/dashboard/11': {'id': 11, 'name': '历史复用看板', 'last_viewed_at': stale,
                'dashcards': [{'id': 110, 'card_id': 42}]},
            '/api/dashboard/12': {'id': 12, 'name': '未记录浏览时间的看板', 'last_viewed_at': None,
                'dashcards': [{'id': 120, 'card_id': 43}]},
            '/api/card/42': {'id': 42, 'name': 'GMV', 'last_used_at': datetime.now(timezone.utc).isoformat(),
                'updated_at': recent, 'database_id': 3,
                'dataset_query': {'type': 'native', 'native': {
                    'query': metric_sql}}},
            '/api/card/43': {'id': 43, 'name': '历史退款卡片', 'last_used_at': None,
                'updated_at': recent, 'database_id': 3,
                'dataset_query': {'type': 'native', 'native': {
                    'query': 'SELECT SUM(amount) FROM dwd_ec.refunds'}}},
            '/api/card/44': {'id': 44, 'name': '过期卡片', 'last_used_at': stale,
                'updated_at': recent, 'database_id': 3,
                'dataset_query': {'type': 'native', 'native': {'query': 'SELECT SUM(amount) FROM dwd_ec.refunds'}}},
        }
        return directory_response(request, values)

    client.app.state.ingestion.transport = httpx.MockTransport(serve)
    source = client.post('/api/ingestion/sources', json={
        'name': '治理用 Metabase', 'provider': 'metabase',
        'config': {'base_url': 'https://metabase.example', 'card_ids': [42, 43, 44],
            'dashboard_discovery': True, 'recent_days': 90},
        'interval_seconds': 3600, 'schedule_enabled': False,
        'credential': 'synthetic-key',
    })
    assert source.status_code == 200, source.text
    source_id = source.json()['id']
    queued = client.post('/api/ingestion/sources/'+source_id+'/scan', json={'idempotency_key': 'governance-001'})
    assert queued.status_code == 200, queued.text
    assert client.post('/api/ingestion/tick').status_code == 200

    imported = client.post('/api/semantic/v1/metric-governance/import', json={
        'source_id': source_id, 'recent_days': 90,
        'include_code_metrics': True, 'include_recent_cards': True,
        'idempotency_key': 'governance-import-001',
    })
    assert imported.status_code == 200, imported.text
    summary = imported.json()
    assert summary['code_metrics'] >= 1
    assert summary['metabase_cards'] == 1
    assert summary['metabase_cards_scanned'] == 3
    assert summary['unknown_usage_excluded'] == 1
    assert summary['stale_usage_excluded'] == 1
    assert summary['pending_review'] == summary['new_items']

    items = client.get('/api/semantic/v1/metric-governance').json()['items']
    metabase = next(item for item in items if item['origin'] == 'metabase_card')
    metabase = client.get('/api/semantic/v1/metric-governance/' + metabase['id']).json()
    assert metabase['state'] == 'pending_review'
    assert metabase['usage']['recent_usage'] is True
    assert metabase['lineage']['requires_dwd_dws_modeling'] is True
    assert metabase['lineage']['metric_evidence'][0] == {
        'key': 'source_tables', 'label': '来源表', 'value': 'ods_ec_saas.orders', 'status': 'found', 'basis': 'Metabase SQL 静态解析'}
    assert next(x for x in metabase['lineage']['metric_evidence'] if x['key']=='measure_field')['value'] == 'order_amt'
    assert next(x for x in metabase['lineage']['metric_evidence'] if x['key']=='aggregation')['value'] == 'SUM'
    assert next(x for x in metabase['lineage']['metric_evidence'] if x['key']=='filters')['status'] == 'not_found'
    assert next(x for x in metabase['lineage']['metric_evidence'] if x['key']=='event_time')['status'] == 'unknown'
    assert {e['kind'] for e in metabase['evidence']} == {'metabase_card_definition', 'metabase_dashboard_usage'}
    dashboard_evidence = [e for e in metabase['evidence'] if e['kind'] == 'metabase_dashboard_usage']
    assert {e['external_key'] for e in dashboard_evidence} == {'dashboard-10.json', 'dashboard-11.json'}
    assert len(metabase['lineage']['dashboard_refs']) == 2

    compact = client.get('/api/semantic/v1/metric-governance?compact=true').json()['items']
    compact_metabase = next(item for item in compact if item['id'] == metabase['id'])
    assert 'evidence' not in compact_metabase
    assert compact_metabase['lineage']['requires_dwd_dws_modeling'] is True
    assert compact_metabase['lineage']['excluded_source'] is False

    root = '/api/semantic/v1/metric-governance/' + metabase['id']
    payload = {'expected_hash': metabase['content_hash']}
    catalog = '/api/ecommerce/catalog?include_directory=true'
    assert not any(x['id'] == metabase['id'] for x in client.get(catalog).json()['items'])
    assert client.post(root + '/publish', json=payload).status_code == 409
    candidate = client.post(root + '/decision', json=payload | {
        'decision': 'new_candidate', 'reason': '保留看板独立定义'}).json()
    assert candidate['state'] == 'new_candidate'
    assert client.post(root + '/publish', json={'expected_hash': '0' * 64}).status_code == 409
    published = client.post(root + '/publish', json=payload)
    assert published.status_code == 200, published.text
    assert published.json()['state'] == 'catalog_published'
    assert client.post(root + '/publish', json=payload).status_code == 200
    entries = client.get(catalog).json()['items']
    assert len([x for x in entries if x['id'] == metabase['id']]) == 1
    assert any(x['id'] == 'ec_gmv' for x in entries)
    entry = next(x for x in entries if x['id'] == metabase['id'])
    assert entry['measure'] == 'SUM(order_amt)'
    assert not entry['can_trial']
    assert entry['evidence'][0]['path'] == 'card-42.json'
    assert not any(x['id'] == metabase['id'] for x in client.get('/api/ecommerce/catalog').json()['items'])
    assert client.get('/api/ecommerce/graph/' + metabase['id']).status_code == 200
    assert client.post('/api/ecommerce/preview', json={'metric_id': metabase['id'],
        'start': '2026-11-10', 'end': '2026-11-10', 'partition': '2026-11-11'}).status_code == 404

    reader_credentials = {'username': 'directory-reader', 'password': 'test-directory-reader'}
    assert client.post('/api/users', json=reader_credentials | {'role': 'reader', 'groups': ['team']}).status_code == 200
    with TestClient(client.app, headers={'Origin': 'http://testserver'}) as reader:
        assert reader.post('/api/login', json=reader_credentials).status_code == 200
        assert reader.post(root + '/publish', json=payload).status_code == 403
        assert any(x['id'] == metabase['id'] for x in reader.get(catalog).json()['items'])

        metric_sql = 'SELECT SUM(adjusted_amt) FROM ods_ec_saas.orders'
        assert client.post('/api/ingestion/sources/'+source_id+'/scan', json={'idempotency_key': 'governance-scan-002'}).status_code == 200
        assert client.post('/api/ingestion/tick').status_code == 200
        updated = client.post('/api/semantic/v1/metric-governance/import', json={
            'source_id': source_id, 'include_code_metrics': False, 'idempotency_key': 'governance-import-002'})
        assert updated.status_code == 200, updated.text
        assert client.get(root).json()['state'] == 'pending_review'
        assert client.post(root + '/publish', json=payload).status_code == 409
        old_entry = next(x for x in reader.get(catalog).json()['items'] if x['id'] == metabase['id'])
        assert old_entry['source_sql'] == entry['source_sql']
        assert old_entry['source_changed'] is True

        assert client.patch('/api/ingestion/sources/'+source_id, json={
            'enabled': True, 'groups': ['restricted'], 'schedule_enabled': False, 'interval_seconds': 3600}).status_code == 200
        assert not any(x['id'] == metabase['id'] for x in reader.get(catalog).json()['items'])
        assert reader.get('/api/ecommerce/graph/' + metabase['id']).status_code == 404


def test_existing_metabase_source_can_enable_dashboard_discovery_without_resaving_credential(client):
    source = client.post('/api/ingestion/sources', json={
        'name': '原有Metabase', 'provider': 'metabase',
        'config': {'base_url': 'https://metabase.example', 'card_ids': [42]},
        'interval_seconds': 3600, 'schedule_enabled': False,
        'credential': 'synthetic-key',
    })
    assert source.status_code == 200, source.text
    source_id = source.json()['id']

    updated = client.patch('/api/ingestion/sources/'+source_id+'/config', json={
        'config': {'base_url': 'https://metabase.example', 'card_ids': [42], 'dashboard_ids': [],
            'database_ids': [], 'dashboard_discovery': True, 'recent_days': 90, 'include_archived': False},
    })

    assert updated.status_code == 200, updated.text
    source_view = client.get('/api/ingestion/sources').json()['items'][0]
    assert source_view['config']['dashboard_discovery'] is True
    assert source_view['config']['recent_days'] == 90
    assert source_view['credential_configured'] is True


def test_metric_governance_preserves_distinct_review_decisions(client):
    def serve(request):
        return httpx.Response(200, json={
            'id': 42, 'name': 'GMV', 'last_used_at': datetime.now(timezone.utc).isoformat(),
            'updated_at': '2026-11-18T00:00:00Z', 'database_id': 3,
            'dataset_query': {'type': 'native', 'native': {'query': 'SELECT SUM(order_amt) FROM dws_ec.dws_trade_order_detail'}},
        })
    client.app.state.ingestion.transport = httpx.MockTransport(serve)
    source = client.post('/api/ingestion/sources', json={
        'name': '审核状态用Metabase', 'provider': 'metabase',
        'config': {'base_url': 'https://metabase.example', 'card_ids': [42]},
        'interval_seconds': 3600, 'schedule_enabled': False, 'credential': 'synthetic-key',
    }).json()
    client.post('/api/ingestion/sources/'+source['id']+'/scan', json={'idempotency_key': 'decision-scan-001'})
    client.post('/api/ingestion/tick')
    imported = client.post('/api/semantic/v1/metric-governance/import', json={
        'source_id': source['id'], 'include_code_metrics': False, 'recent_days': 90,
        'idempotency_key': 'decision-import-001',
    }).json()
    item = next(item for item in client.get('/api/semantic/v1/metric-governance').json()['items'])

    decision = client.post('/api/semantic/v1/metric-governance/'+item['id']+'/decision', json={
        'expected_hash': item['content_hash'], 'decision': 'conflict', 'reason': '报表过滤与现行口径冲突',
    })

    assert decision.status_code == 200, decision.text
    assert decision.json()['state'] == 'conflict'
    assert decision.json()['review_reason'] == '报表过滤与现行口径冲突'


def test_code_intake_includes_scenario_and_distinct_warehouse_candidates(client):
    root = '/api/semantic/v1/metric-governance'
    result = client.post(root+'/import', json={'include_recent_cards': False, 'idempotency_key':'code-catalog-test'})
    assert result.status_code == 200
    items = client.get(root).json()['items']
    margin = next(x for x in items if x['metric_id'] == 'ec_valid_order_margin_rate')
    assert margin['lineage']['aggregation'] == 'ratio'
    assert margin['lineage']['execution_scope'] == 'governance_only'
    assert margin['state'] == 'pending_review'
    assert any(e.get('kind') == 'warehouse_sql' and e.get('sha256') for e in margin['evidence'])
    gmv = [x for x in items if x['metric_id'] == 'ec_gmv']
    assert len(gmv) == 2
    assert {x['lineage']['tables'][0] for x in gmv} == {'dws_ec.dws_trade_order_detail','dwd_ec.dwd_trade_df_order_sku_detail'}
    assert all(x['state'] == 'pending_review' for x in gmv)


def test_metabase_card_with_multiple_measures_preserves_grain_and_aliases():
    from kgsp.report_measures import report_measures
    native = {'type':'native','native':{'query':'SELECT category, SUM(price) AS gmv, COUNT(DISTINCT order_id) AS orders FROM dws_ec.orders GROUP BY category'}}
    measures = report_measures(native, {})
    assert [m['name'] for m in measures] == ['gmv','orders']
    assert measures[0]['expression'] == 'SUM(price)'
    assert report_measures({'type':'native','native':{'query':'SELECT id, category FROM dws_ec.orders'}},{}) == []


def test_saved_credential_cannot_be_retargeted_to_another_host(client):
    src=client.post('/api/ingestion/sources',json={'name':'测试','provider':'metabase','config':{
        'base_url':'https://metabase.example','card_ids':[42]},'credential':'synthetic','schedule_enabled':False}).json()
    r=client.patch('/api/ingestion/sources/'+src['id']+'/config',json={'config':{
        'base_url':'https://second.example','dashboard_discovery':True}})
    assert r.status_code == 409


def test_warehouse_sql_outputs_are_reviewable_without_a_yaml_definition(client,tmp_path,monkeypatch):
    root=tmp_path/'warehouse'
    path=root/'DWS_EC'/'sales.sql'
    path.parent.mkdir(parents=True)
    path.write_text('INSERT OVERWRITE TABLE dws_ec.sales SELECT category, SUM(amount) AS turnover FROM dwd_ec.order_lines GROUP BY category;')
    monkeypatch.setenv('ZHOSS_SQL_PROJECT',str(root))
    url='/api/semantic/v1/metric-governance'
    client.post(url+'/import',json={'include_recent_cards':False,'idempotency_key':'warehouse-sql-test'}).raise_for_status()
    row=next(i for i in client.get(url).json()['items'] if i['metric_id']=='dws_ec.sales.turnover')
    assert row['state']=='pending_review'
    assert row['lineage']['tables']==['dwd_ec.order_lines']
    assert row['lineage']['grain']=='category'
    assert client.get(url+'/'+row['id']+'/sql/0').json()['sql']==path.read_text()


def test_projected_measures_remain_visible_through_sql_and_mbql_filters():
    from kgsp.report_measures import report_measures
    query={'type':'native','native':{'query':'WITH roll AS (SELECT cat, SUM(amount) AS pay FROM dws_ec.sales GROUP BY cat) SELECT cat, pay * 100 AS cents FROM roll'}}
    assert [m['name'] for m in report_measures(query,{})]==['cents']
    stages=[{'aggregation':[['sum',{'name':'退款额'},['field',{},1]]]},{'filters':[['>',{},['field',{},2],0]]}]
    assert [m['name'] for m in report_measures({'stages':stages},{})]==['退款额']


def test_modern_metabase_saved_question_has_versioned_upstream_sql_evidence():
    values={'/api/card/42':{'id':42,'name':'趋势','dataset_query':{'lib/type':'mbql/query','stages':[
        {'lib/type':'mbql.stage/mbql','source-card':99,'aggregation':[['count',{}]]}]}},
        '/api/card/99':{'id':99,'name':'已保存的上游','dataset_query':{'type':'native','native':{'query':'SELECT amount FROM dws_ec.sales'}}}}
    items=collect('metabase',{'base_url':'https://metabase.example','card_ids':[42]},None,'mock',
                  httpx.MockTransport(lambda request:httpx.Response(200,json=values[request.url.path])))
    import json
    lineage=json.loads(items[0].raw)['lineage']
    assert lineage['tables']==['dws_ec.sales']
    assert lineage['source_cards'][0]['id']==99
    assert len(lineage['source_cards'][0]['sha256'])==64


def checked(response):
    assert response.status_code == 200, response.text
    return response.json()


def item_url(item):
    return GOVERNANCE + '/' + item['id']


def action_body(item, reason):
    return {'expected_hash': item['content_hash'], 'expected_version': item['publication']['version'],
            'reason': reason}


def approve_candidate(client, item, reason='已核对当前来源'):
    return checked(client.post(item_url(item) + '/decision', json={
        'expected_hash': item['content_hash'], 'decision': 'new_candidate', 'reason': reason}))


def directory(client):
    return {i['id']: i for i in checked(client.get(DIRECTORY))['items'] if i.get('directory_only')}


def import_code(client):
    return checked(client.post(GOVERNANCE + '/import', json={
        'include_recent_cards': False, 'idempotency_key': 'test-code-directory'}))


@pytest.fixture
def code_variants(client, tmp_path, monkeypatch):
    layer = tmp_path / 'warehouse' / 'DWS_EC'
    layer.mkdir(parents=True)
    for name, column in [('a', 'amount'), ('b', 'adjusted_amount')]:
        (layer / (name + '.sql')).write_text(
            f'INSERT OVERWRITE TABLE dws_ec.sales SELECT SUM({column}) AS turnover FROM dwd_ec.lines')
    monkeypatch.setenv('ZHOSS_SQL_PROJECT', str(layer.parent))
    import_code(client)
    rows = checked(client.get(GOVERNANCE, params={'origin': 'code_metric', 'compact': True}))['items']
    variants = sorted((r for r in rows if r['metric_id'] == 'dws_ec.sales.turnover'), key=lambda r: r['stable_key'])
    assert len(variants) == 2 and variants[0]['id'] != variants[1]['id']
    return variants


def test_catalog_withdraw_restore_replays_and_keeps_code_sources_independent(client, code_variants, monkeypatch):
    first, second = code_variants
    root = item_url(first)
    never = {'status': 'never', 'version': 0, 'history': []}
    assert checked(client.get(root))['publication'] == never
    reviewed = approve_candidate(client, first)
    assert reviewed['publication'] == never
    assert client.post(root + '/withdraw', json=action_body(reviewed, '未曾上架')).status_code == 409
    publish = action_body(reviewed, '已交叉核对')
    published = checked(client.post(root + '/publish', json=publish))
    v1 = published['publication']['version']
    assert published['state'] == 'catalog_published' and v1 > 0
    assert checked(client.post(root + '/publish', json=publish)) == published
    assert client.post(root + '/publish', json=publish | {'reason': '另一项申请'}).status_code == 409

    sibling = approve_candidate(client, second)
    sibling = checked(client.post(item_url(second) + '/publish', json=action_body(sibling, '另一条 SQL 已核对')))
    assert sibling['publication']['version'] > v1
    visible = directory(client)
    assert set(visible) == {first['id'], second['id']}
    assert visible[first['id']]['measure'] != visible[second['id']]['measure']
    assert not visible[first['id']]['can_trial']
    trial_catalog = checked(client.get('/api/ecommerce/catalog'))['items']
    assert all(row['id'] != first['id'] for row in trial_catalog)

    withdraw = action_body(published, '口径暂停使用')
    withdrawn = checked(client.post(root + '/withdraw', json=withdraw))
    v2 = withdrawn['publication']['version']
    assert v2 > sibling['publication']['version']
    assert withdrawn['publication']['status'] == 'withdrawn' and withdrawn['state'] == 'catalog_withdrawn'
    assert withdrawn['review_reason'] == reviewed['review_reason']
    assert checked(client.post(root + '/withdraw', json=withdraw)) == withdrawn
    assert checked(client.post(root + '/withdraw', json=withdraw | {'expected_version': v2})) == withdrawn
    assert client.post(root + '/withdraw', json=withdraw | {'expected_version': sibling['publication']['version']}).status_code == 409
    assert set(directory(client)) == {second['id']}
    assert client.get('/api/ecommerce/graph/' + first['id']).status_code == 404
    assert client.get('/api/ecommerce/graph/' + second['id']).status_code == 200
    assert checked(client.get('/api/ecommerce/catalog'))['items'] == trial_catalog
    assert client.post(root + '/publish', json={'expected_hash': first['content_hash']}).status_code == 409
    assert client.post(root + '/publish', json=publish).status_code == 409

    import_code(client)
    assert checked(client.get(root)) == withdrawn
    assert set(directory(client)) == {second['id']}
    store = client.app.state.store
    traced = []
    connect = store.connect

    def trace_connection():
        db = connect()
        db.set_trace_callback(traced.append)
        return db

    with monkeypatch.context() as patch:
        patch.setattr(store, 'connect', trace_connection)
        rows = checked(client.get(GOVERNANCE, params={'state': 'catalog_withdrawn', 'compact': True}))['items']
    assert [row['publication'] for row in rows] == [{'status': 'withdrawn', 'version': v2}]
    assert len([sql for sql in traced if 'kp_metric_directory_releases' in sql]) == 1

    restore = action_body(withdrawn, '同版复核恢复')
    restored = checked(client.post(root + '/publish', json=restore))
    assert checked(client.post(root + '/publish', json=restore)) == restored
    assert restored['state'] == 'catalog_published' and restored['publication']['status'] == 'published'
    assert client.get('/api/ecommerce/graph/' + first['id']).status_code == 200
    assert directory(client)[first['id']]['content_hash'] == first['content_hash']
    assert client.post(root + '/withdraw', json=withdraw).status_code == 409
    assert client.post(root + '/publish', json=publish).status_code == 409
    history = restored['publication']['history']
    assert [(e['action'], e['version'], e['reason']) for e in history] == [
        ('publish', restored['publication']['version'], restore['reason']),
        ('withdraw', v2, withdraw['reason']), ('publish', v1, publish['reason'])]
    for event in history:
        assert set(event) == {'action', 'version', 'reason', 'actor', 'at'}
        assert event['actor'] == 'governance-admin'
        assert abs(datetime.now(timezone.utc).timestamp() - event['at']) < 300
    assert checked(client.get(item_url(second))) == sibling
    assert checked(client.get(root)) == restored
    records = store.rows("SELECT detail FROM audit WHERE target=? AND action LIKE 'metric_governance.catalog_%' ORDER BY id", (first['id'],))
    assert [json.loads(r['detail'])['reason'] for r in records] == [publish['reason'], withdraw['reason'], restore['reason']]


def test_publication_requires_complete_versioned_requests_and_current_code(client, code_variants, tmp_path):
    item = approve_candidate(client, code_variants[0])
    root = item_url(item)
    legacy = {'expected_hash': item['content_hash']}
    valid = action_body(item, '同意上架')
    for bad in [legacy | {'reason': '遗漏版本'}, legacy | {'expected_version': 0},
                valid | {'reason': '   '}, valid | {'reason': None}, valid | {'expected_version': None},
                valid | {'expected_version': -1}, valid | {'expected_version': True},
                valid | {'expected_version': '0'}, valid | {'reason': '重' * 2001}]:
        for action in ('publish', 'withdraw'):
            assert client.post(root + '/' + action, json=bad).status_code == 422
    assert client.post(root + '/withdraw', json=legacy).status_code == 422
    assert checked(client.get(root))['publication']['history'] == []
    published = checked(client.post(root + '/publish', json=legacy))
    assert checked(client.post(root + '/publish', json=legacy)) == published
    removed = checked(client.post(root + '/withdraw', json=action_body(published, '暂停')))
    assert client.post(root + '/publish', json=legacy).status_code == 409
    source_file = tmp_path / 'warehouse' / 'DWS_EC' / 'a.sql'
    source_file.write_text(source_file.read_text().replace('SUM(amount)', 'SUM(new_amount)'))
    assert client.post(root + '/publish', json=action_body(removed, '核对原版')).status_code == 409
    assert checked(client.get(root)) == removed
    import_code(client)
    pending = checked(client.get(root))
    assert pending['content_hash'] != item['content_hash']
    assert pending['state'] == 'pending_review' and pending['publication'] == removed['publication']
    assert client.post(root + '/publish', json=action_body(pending, '尚未审核')).status_code == 409
    assert item['id'] not in directory(client)


@pytest.fixture
def metabase_source(client):
    card = {'id': 42, 'name': '报表收入', 'database_id': 3,
            'last_used_at': datetime.now(timezone.utc).isoformat(),
            'dataset_query': {'type': 'native', 'native': {'query': 'SELECT SUM(amount) FROM dws_ec.sales'}}}
    client.app.state.ingestion.transport = httpx.MockTransport(
        lambda request: directory_response(request, {'/api/card/42': card}))
    source = checked(client.post('/api/ingestion/sources', json={
        'name': '目录版本验收', 'provider': 'metabase', 'config': {'base_url': 'https://metabase.example', 'card_ids': [42]},
        'schedule_enabled': False, 'credential': 'test-key'}))
    return source['id'], card


def scan_card(client, source_id, key):
    checked(client.post(f'/api/ingestion/sources/{source_id}/scan', json={'idempotency_key': key}))
    checked(client.post('/api/ingestion/tick'))


def import_card(client, source_id):
    checked(client.post(GOVERNANCE + '/import', json={
        'source_id': source_id, 'include_code_metrics': False, 'idempotency_key': 'catalog-import-card'}))
    items = checked(client.get(GOVERNANCE, params={'origin': 'metabase_card'}))['items']
    assert len(items) == 1
    return checked(client.get(item_url(items[0])))


def test_withdraw_old_snapshot_while_pending_and_publish_new_review_over_online_version(client, metabase_source):
    source_id, card = metabase_source
    scan_card(client, source_id, 'card-scan-v1')
    original = approve_candidate(client, import_card(client, source_id), '审核初版')
    root = item_url(original)
    publish = action_body(original, '初版开放目录')
    online = checked(client.post(root + '/publish', json=publish))
    original_version = online['publication']['version']

    card['dataset_query']['native']['query'] = 'SELECT SUM(adjusted_amount) FROM dws_ec.sales'
    scan_card(client, source_id, 'card-scan-v2')
    assert client.post(root + '/publish', json=publish).status_code == 409
    pending = import_card(client, source_id)
    assert pending['state'] == 'pending_review' and pending['publication'] == online['publication']
    old_entry = directory(client)[online['id']]
    assert old_entry['source_changed'] and old_entry['source_sql'] == 'SELECT SUM(amount) FROM dws_ec.sales'
    assert client.post(root + '/withdraw', json=action_body(online, '过期来源')).status_code == 409
    withdraw = action_body(pending, '撤回旧口径，新修订待审')
    removed = checked(client.post(root + '/withdraw', json=withdraw))
    assert removed['state'] == 'pending_review' and removed['content_hash'] == pending['content_hash']
    assert removed['reviewed_by'] is None and removed['review_reason'] is None
    assert removed['publication']['status'] == 'withdrawn'
    assert checked(client.post(root + '/withdraw', json=withdraw)) == removed
    assert online['id'] not in directory(client)
    assert client.get('/api/ecommerce/graph/' + online['id']).status_code == 404
    store = client.app.state.store
    event = json.loads(store.one("SELECT detail FROM audit WHERE target=? AND action='metric_governance.catalog_withdrawn'",
                                 (online['id'],))['detail'])
    assert event == {'previous_version': original_version, 'version': removed['publication']['version'],
                     'content_hash': online['content_hash'], 'expected_hash': pending['content_hash'], 'reason': withdraw['reason']}
    assert import_card(client, source_id) == removed
    assert client.post(root + '/publish', json=action_body(removed, '免审恢复')).status_code == 409
    reviewed = approve_candidate(client, removed, '重新审核调整金额')
    assert reviewed['publication'] == removed['publication']
    assert client.post(root + '/publish', json={'expected_hash': reviewed['content_hash']}).status_code == 409
    v2 = checked(client.post(root + '/publish', json=action_body(reviewed, '新修订上线')))
    assert directory(client)[online['id']]['source_sql'] == card['dataset_query']['native']['query']

    card['dataset_query']['native']['query'] = 'SELECT SUM(net_amount) FROM dws_ec.sales'
    scan_card(client, source_id, 'card-scan-v3')
    latest = approve_candidate(client, import_card(client, source_id), '三版审核')
    assert latest['state'] == 'new_candidate' and latest['publication'] == v2['publication']
    replace = action_body(latest, '直接替换在线版')
    assert client.post(root + '/publish', json=replace | {'expected_version': original_version}).status_code == 409
    replaced = checked(client.post(root + '/publish', json=replace))
    assert replaced['state'] == 'catalog_published' and checked(client.post(root + '/publish', json=replace)) == replaced
    assert [e['action'] for e in replaced['publication']['history']] == ['publish', 'publish', 'withdraw', 'publish']
    new_entry = directory(client)[online['id']]
    assert new_entry['source_sql'] == card['dataset_query']['native']['query'] and not new_entry['source_changed']
    assert checked(client.get('/api/ecommerce/graph/' + online['id']))['content_hash'] == latest['content_hash']
    assert client.post(root + '/withdraw', json=withdraw).status_code == 409


def test_directory_actions_require_reviewer_sessions_and_visible_enabled_source(client, metabase_source):
    source_id, _ = metabase_source
    scan_card(client, source_id, 'test-source-access')
    item = import_card(client, source_id)
    root = item_url(item)
    body = action_body(item, '申请上架')
    headers = {'Origin': 'http://testserver'}
    password = 'fixture-test-password'
    for name, role in [('审阅员', 'reviewer'), ('普通读者', 'reader')]:
        checked(client.post('/api/users', json={'username': name, 'password': password, 'role': role, 'groups': ['team']}))
    with TestClient(client.app, headers=headers) as reviewer, TestClient(client.app, headers=headers) as reader:
        assert reader.post(root + '/publish', json=body).status_code == 401
        checked(reviewer.post('/api/login', json={'username': '审阅员', 'password': password}))
        checked(reader.post('/api/login', json={'username': '普通读者', 'password': password}))
        store = client.app.state.store
        api_key = 'synthetic-reviewer-api-key'
        with store.transaction() as db:
            db.execute('UPDATE users SET api_hash=? WHERE username=?', (hashlib.sha256(api_key.encode()).hexdigest(), '审阅员'))
        token = checked(client.post('/api/semantic/v1/access-tokens', json={'name': '目录鉴权回归', 'days': 1}))['token']
        decision = {'expected_hash': item['content_hash'], 'decision': 'new_candidate', 'reason': '审核当前定义'}
        assert reader.post(root + '/decision', json=decision).status_code == 403
        assert client.post(root + '/decision', json=decision, headers={'Authorization': 'Bearer ' + token}).status_code == 403
        approved = checked(client.post(root + '/decision', json=decision, headers={'Authorization': 'Bearer ' + api_key}))
        assert approved['state'] == 'new_candidate' and approved['reviewed_by'] == '审阅员'
        for action in ('publish', 'withdraw'):
            assert reader.post(root + '/' + action, json=body).status_code == 403
            for bearer in (api_key, token):
                assert client.post(root + '/' + action, json=body, headers={'Authorization': 'Bearer ' + bearer}).status_code == 403
        online = checked(reviewer.post(root + '/publish', json=body))
        assert online['publication']['history'][0]['actor'] == '审阅员'
        assert item['id'] in directory(reader)
        withdraw = action_body(online, '审核人撤回')
        assert reader.post(root + '/withdraw', json=withdraw).status_code == 403
        removed = checked(reviewer.post(root + '/withdraw', json=withdraw))
        assert removed['publication']['history'][0]['actor'] == '审阅员'
        assert reader.get('/api/ecommerce/graph/' + item['id']).status_code == 404
        restore = action_body(removed, '另一会话恢复')
        checked(client.post(root + '/publish', json=restore))
        policy = {'enabled': False, 'groups': ['team'], 'schedule_enabled': False, 'interval_seconds': 3600}
        checked(client.patch('/api/ingestion/sources/' + source_id, json=policy))
        assert client.post(root + '/publish', json=restore).status_code == 404
        assert client.get(root).status_code == 404
        checked(client.patch('/api/ingestion/sources/' + source_id, json=policy | {'enabled': True, 'groups': ['other']}))
        assert reviewer.get(root).status_code == 404
        assert reviewer.post(root + '/withdraw', json=withdraw).status_code == 404
        assert client.post(root + '/decision', json=decision, headers={'Authorization': 'Bearer ' + api_key}).status_code == 404
        assert client.post(root + '/publish', json=restore).status_code == 404
        assert item['id'] not in directory(reader)
        assert reader.get('/api/ecommerce/graph/' + item['id']).status_code == 404


def test_management_can_find_and_withdraw_inactive_publications_without_reenabling_intake(client, metabase_source):
    source_id, card = metabase_source
    card['last_used_at'] = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
    card['dataset_query']['native']['query'] = 'SELECT SUM(amount) AS income, COUNT(*) AS orders FROM dws_ec.sales'
    scan_card(client, source_id, 'scope-scan-once')
    batch = {'source_id': source_id, 'include_code_metrics': False, 'idempotency_key': 'scope-import-card'}
    checked(client.post(GOVERNANCE + '/import', json=batch | {'recent_days': 90}))
    params = {'origin': 'metabase_card', 'compact': True}
    history_params = params | {'include_catalog_history': True}
    active = checked(client.get(GOVERNANCE, params=params))['items']
    assert len(active) == 2 and all(r['intake_active'] is True for r in active)
    reviewed = approve_candidate(client, active[0])
    root = item_url(reviewed)
    assert reviewed['intake_active'] is True
    online = checked(client.post(root + '/publish', json=action_body(reviewed, '显示已验证指标')))

    # The same scanned revision falls outside a narrower intake window.
    summary = checked(client.post(GOVERNANCE + '/import', json=batch | {'recent_days': 1}))
    assert summary['pending_review'] == 0 and summary['stale_usage_excluded'] == 1
    assert checked(client.get(GOVERNANCE, params=params))['items'] == []
    assert checked(client.get(GOVERNANCE + '/summary'))['total'] == 0
    historical = checked(client.get(GOVERNANCE, params=history_params))['items']
    assert [(r['id'], r['intake_active'], r['publication']['status']) for r in historical] == [
        (online['id'], False, 'published')]
    assert checked(client.get(root))['intake_active'] is False and online['id'] in directory(client)
    never = active[1]
    assert client.post(item_url(never) + '/decision', json={
        'expected_hash': never['content_hash'], 'decision': 'new_candidate', 'reason': '已移出采集'}).status_code == 409
    removed = checked(client.post(root + '/withdraw', json=action_body(online, '移出近期使用范围')))
    assert removed['intake_active'] is False and removed['state'] == 'catalog_withdrawn'
    assert online['id'] not in directory(client)
    assert client.get('/api/ecommerce/graph/' + online['id']).status_code == 404
    rows = checked(client.get(GOVERNANCE, params=history_params | {'state': 'catalog_withdrawn'}))['items']
    assert [r['id'] for r in rows] == [online['id']] and rows[0]['publication']['status'] == 'withdrawn'
    assert client.post(root + '/publish', json=action_body(removed, '仍不在范围')).status_code == 409
    assert checked(client.get(root)) == removed

    checked(client.post(GOVERNANCE + '/import', json=batch | {'recent_days': 90}))
    returned = checked(client.get(root))
    assert returned['intake_active'] is True and returned['publication'] == removed['publication']
    assert online['id'] not in directory(client)
    checked(client.patch('/api/ingestion/sources/' + source_id, json={
        'enabled': False, 'groups': ['team'], 'schedule_enabled': False, 'interval_seconds': 3600}))
    assert checked(client.get(GOVERNANCE, params=history_params))['items'] == []


def concurrent_actions(client, item, commands):
    barrier = Barrier(len(commands))

    def post(command):
        action, body = command
        barrier.wait(timeout=10)
        return client.post(item_url(item) + '/' + action, json=body)

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        return list(pool.map(post, commands))


def test_competing_catalog_commands_commit_once_and_return_the_winning_cursor(client, code_variants, tmp_path):
    item = approve_candidate(client, code_variants[0])
    first = action_body(item, '并行首次发布')
    duplicates = concurrent_actions(client, item, [('publish', first)] * 4)
    views = [checked(result) for result in duplicates]
    assert views.count(views[0]) == 4 and len(views[0]['publication']['history']) == 1

    source_file = tmp_path / 'warehouse' / 'DWS_EC' / 'a.sql'
    source_file.write_text(source_file.read_text().replace('SUM(amount)', 'SUM(net_amount)'))
    import_code(client)
    reviewed = approve_candidate(client, checked(client.get(item_url(item))))
    base = reviewed['publication']['version']
    commands = [('publish', action_body(reviewed, '替换在线口径')), ('withdraw', action_body(reviewed, '撤回旧口径'))]
    replies = concurrent_actions(client, item, commands)
    assert sorted(r.status_code for r in replies) == [200, 409]
    winner, denied = (0, 1) if replies[0].status_code == 200 else (1, 0)
    current = checked(client.get(item_url(item)))
    assert current == checked(replies[winner])
    history = current['publication']['history']
    assert len(history) == 2 and history[0]['version'] > base and history[1]['version'] == base
    assert (history[0]['action'], history[0]['reason']) == (commands[winner][0], commands[winner][1]['reason'])
    action, request = commands[winner]
    assert checked(client.post(item_url(item) + '/' + action, json=request)) == current
    action, request = commands[denied]
    assert client.post(item_url(item) + '/' + action, json=request).status_code == 409
    assert (item['id'] in directory(client)) == (commands[winner][0] == 'publish')
    assert current['state'] == ('catalog_published' if commands[winner][0] == 'publish' else 'new_candidate')


def test_publication_reads_review_snapshot_and_role_after_acquiring_write_lock(client, code_variants, monkeypatch):
    item = code_variants[0]
    root = item_url(item)
    store = client.app.state.store
    transaction = store.transaction
    waiting = Event()

    @contextmanager
    def signal_before_lock():
        waiting.set()
        with transaction() as db:
            yield db

    monkeypatch.setattr(store, 'transaction', signal_before_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction() as db:
            db.execute('''UPDATE kp_metric_governance_items SET state='new_candidate',
                reviewed_by='另一位审核人', review_reason='锁内提交的审核意见' WHERE id=?''', (item['id'],))
            future = pool.submit(client.post, root + '/publish', json=action_body(item, '开放当前修订'))
            assert waiting.wait(10)
        published = checked(future.result(timeout=15))
        assert published['review_reason'] == '锁内提交的审核意见'
        assert directory(client)[item['id']]['review_reason'] == '锁内提交的审核意见'
        waiting.clear()
        with transaction() as db:
            db.execute("UPDATE users SET role='reader' WHERE username='governance-admin'")
            future = pool.submit(client.post, root + '/withdraw', json=action_body(published, '权限已变化'))
            assert waiting.wait(10)
        assert future.result(timeout=15).status_code == 403
        assert item['id'] in directory(client)


def test_failed_audit_rolls_back_catalog_and_governance_state(client, code_variants):
    reviewed = approve_candidate(client, code_variants[0])
    root = item_url(reviewed)
    online = checked(client.post(root + '/publish', json=action_body(reviewed, '初版上线')))
    store = client.app.state.store
    with store.transaction() as db:
        db.execute("""CREATE TRIGGER reject_fixture_audit BEFORE INSERT ON audit
            WHEN NEW.action='metric_governance.catalog_withdrawn'
            BEGIN SELECT RAISE(ABORT, 'fixture audit unavailable'); END""")
    withdraw = action_body(online, '撤回申请')
    assert client.post(root + '/withdraw', json=withdraw).status_code == 409
    assert checked(client.get(root)) == online
    assert reviewed['id'] in directory(client)
    with store.transaction() as db:
        db.execute('DROP TRIGGER reject_fixture_audit')
    committed = checked(client.post(root + '/withdraw', json=withdraw))
    assert len(committed['publication']['history']) == 2


def test_migrate_four_online_legacy_items_with_history_and_reopen_after_withdrawal(tmp_path, monkeypatch):
    from kgsp.store import SCHEMA
    from kgsp.kb.db import Database

    home = tmp_path / 'legacy-home'
    source_file = tmp_path / 'legacy.sql'
    source_file.write_text('SELECT SUM(amount) FROM dws_ec.sales')
    monkeypatch.setenv('ZHOSS_SQL_PROJECT', str(tmp_path))
    evidence = [{'kind': 'warehouse_sql', 'path': str(source_file),
                 'sha256': hashlib.sha256(source_file.read_bytes()).hexdigest()}]
    old = Database(home)
    versions = [7, 11, 20, 25]
    keys = [f'mgi_legacy_{v}' for v in versions]
    with old.connect() as db:
        # Original on-disk schema. One item also has an older, superseded snapshot.
        db.execute('''CREATE TABLE kp_metric_directory_releases(
            version INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES kp_metric_governance_items(id),
            source_id TEXT, content_hash TEXT NOT NULL, snapshot TEXT NOT NULL,
            published_by TEXT NOT NULL, published_at REAL NOT NULL)''')
        db.executescript(SCHEMA)
        assert 'action' not in {r['name'] for r in db.execute('PRAGMA table_info(kp_metric_directory_releases)')}
        for key, version in zip(keys, versions):
            label = '旧指标' + str(version)
            content_hash = f'{version:064x}'
            lineage = {'formula': 'SUM(amount)', 'tables': ['dws_ec.sales']}
            at = 1_730_000_000.5 + version
            db.execute('''INSERT INTO kp_metric_governance_items
                (id,stable_key,origin,metric_id,name,definition,evidence,usage,lineage,state,content_hash,
                 created,updated,reviewed_by,review_reason) VALUES (?,?,'code_metric','metric',?,?,?,'{}',?,
                 'catalog_published',?,?,?,'旧审核人','旧审核意见')''',
                (key, key, label, json.dumps(label), json.dumps(evidence), json.dumps(lineage), content_hash, at, at))
            snapshot = {'id': key, 'label': label, 'definition': label, 'measure': 'SUM(amount)', 'tables': ['dws_ec.sales'],
                        'evidence': evidence, 'content_hash': content_hash, 'directory_only': True, 'can_trial': False,
                        'review_reason': '旧审核意见'}
            db.execute('INSERT INTO kp_metric_directory_releases VALUES (?,?,NULL,?,?,?,?)',
                       (version, key, content_hash, json.dumps(snapshot), '旧发布人', at))
            if key == keys[0]:
                earlier = snapshot | {'content_hash': 'f' * 64, 'label': '曾被替换的旧口径'}
                db.execute('INSERT INTO kp_metric_directory_releases VALUES (?,?,NULL,?,?,?,?)',
                           (2, key, earlier['content_hash'], json.dumps(earlier), '早期发布人', at - 100))

    original_columns = '''SELECT version,item_id,source_id,content_hash,snapshot,published_by,published_at
        FROM kp_metric_directory_releases WHERE version<=25 ORDER BY version'''
    original = old.rows(original_columns)
    credentials = {'username': 'migration-admin', 'password': 'migration-test-password'}
    headers = {'Origin': 'http://testserver'}
    with TestClient(isolated_app(home), headers=headers) as upgraded:
        checked(upgraded.post('/api/setup', json=credentials))
        assert set(directory(upgraded)) == set(keys)
        assert old.rows(original_columns) == original
        for key, version in zip(keys, versions):
            item = checked(upgraded.get(GOVERNANCE + '/' + key))
            pub = item['publication']
            assert pub['status'] == 'published' and pub['version'] == version
            assert pub['history'][0] == {'version': version, 'action': 'publish', 'actor': '旧发布人',
                                         'reason': '旧版上架未单独记录理由', 'at': 1_730_000_000.5 + version}
            assert [entry['version'] for entry in pub['history']] == ([version, 2] if key == keys[0] else [version])
            assert directory(upgraded)[key]['review_reason'] == '旧审核意见'
        published = checked(upgraded.get(GOVERNANCE + '/' + keys[0]))
        withdraw = action_body(published, '迁移后撤下第一项')
        removed = checked(upgraded.post(item_url(published) + '/withdraw', json=withdraw))
        assert removed['publication']['version'] > max(versions)

    with TestClient(isolated_app(home), headers=headers) as reopened:
        checked(reopened.post('/api/login', json=credentials))
        assert set(directory(reopened)) == set(keys[1:])
        root = item_url(removed)
        assert checked(reopened.get(root)) == removed
        assert checked(reopened.post(root + '/withdraw', json=withdraw)) == removed
        assert reopened.post(root + '/publish', json={'expected_hash': removed['content_hash']}).status_code == 409
        assert reopened.get('/api/ecommerce/graph/' + keys[0]).status_code == 404
        restored = checked(reopened.post(root + '/publish', json=action_body(removed, '确认原修订恢复')))
        assert restored['state'] == 'catalog_published' and set(directory(reopened)) == set(keys)
        snapshots = old.rows('SELECT snapshot FROM kp_metric_directory_releases WHERE item_id=? AND version>=? ORDER BY version',
                             (keys[0], versions[0]))
        assert snapshots == [snapshots[0]] * 3
        assert old.rows(original_columns) == original
