"""Topic directory acceptance on an isolated store, through the production app and reviewer session."""
import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from kgsp.app import create_app
from kgsp.metric_topics import ROOT
from kgsp.metric_topics_evidence import page_facts
from kgsp.kb.auth import digest as token_hash
from kgsp.kb.service import Problem, encoded


class Fixture:
    def __init__(self, api, warehouse):
        self.api, self.app, self.warehouse = api, api.app, warehouse
        self.store = api.app.state.store
        self.gov = api.app.state.metric_governance
        self.ids = {}
        self.ref = warehouse / 'fixture.sql'
        self.ref.write_text('SELECT SUM(order_amt) FROM test_orders')

    def add(self, key, *, name, measure=None, formula=None, card=None, source='bi', index=0,
            title=None, sql=None, lineage=None, archived=False):
        if card is None:
            metric_id, origin, local_key = key, 'code_metric', key
            source = obj = None
            revision = hashlib.sha256(self.ref.read_bytes()).hexdigest()
            evidence = [{'kind': 'warehouse_sql', 'path': str(self.ref), 'locator': key, 'sha256': revision}]
            base = {}
        else:
            metric_id, origin = None, 'metabase_card'
            local_key = str(card) + (f':measure:{index}' if measure else '')
            obj = f'{source}-card-{card}'
            revision = 'revision-1'
            query = {'lib/type': 'mbql/query', 'stages': [{'lib/type': 'mbql.stage/native',
                       'native': sql or 'SELECT 1'}]}
            evidence = [{'kind': 'metabase_card_definition', 'source_id': source, 'object_id': obj,
                         'external_key': f'card-{card}.json', 'revision_id': revision, 'locator': 'dataset_query',
                         'sha256': hashlib.sha256(encoded(query).encode()).hexdigest(), 'quote': query}]
            base = {'classification': 'measure' if measure else 'report_needs_metric_review',
                    'card_name': title or name, 'dashboard_refs': [{'dashboard_name': '交易专题看板'}]}
        definition = base | {'measure': measure, 'formula': formula, 'tables': ['fixture.orders']} | (lineage or {})
        item = {'id': local_key, 'metric_id': metric_id, 'origin': origin, 'name': name, 'definition': name,
                'source_id': source, 'source_object_id': obj, 'source_revision': revision, 'usage': {},
                'evidence': evidence, 'lineage': definition}
        with self.store.transaction() as db:
            if obj:
                db.execute("INSERT OR IGNORE INTO kp_ingestion_objects VALUES(?,?,?,?,'current')",
                           (obj, source, f'card-{card}.json', revision))
            _, saved = self.gov._upsert(item, db)
            self.ids[key] = saved['id']
            if archived:
                db.execute('INSERT INTO kp_metric_intake_inactive VALUES(?)', (saved['id'],))
        return saved['id']

    def get(self, path, **params):
        response = self.api.get(ROOT + path, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def topics(self, **params):
        return self.get('/topics', page_size=200, **params)

    def group(self, key, **params):
        return self.get('/topics/' + key + '/candidates', **params)

    def detail(self, key):
        return self.get('/candidates/' + self.ids[key])

    def decide(self, key, action, **fields):
        row = self.detail(key)
        return self.api.post(ROOT + '/candidates/' + row['id'] + '/decision', json={
            'action': action, 'expected_hash': row['content_hash'], 'expected_version': row['review_version'],
            'idempotency_key': key + '-' + action, 'reason': '核对已冻结的测试证据', **fields})

    def body(self, key, action, **fields):
        return {'action': action, 'expected_revision': self.group(key)['topic']['revision'],
                'idempotency_key': 'change-' + action + '-' + key, 'reason': '已核对主题和候选', **fields}

    def change(self, key, body):
        return self.api.post(ROOT + '/topics/' + key + '/changes', json=body)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    home, warehouse = tmp_path / 'home', tmp_path / 'warehouse'
    warehouse.mkdir()
    monkeypatch.setenv('ZHOSS_HOME', str(home))
    monkeypatch.setenv('ZHOSS_SQL_PROJECT', str(warehouse))
    app = create_app(home, run_workers=False)
    with TestClient(app, headers={'Origin': 'http://testserver'}) as api:
        assert api.post('/api/setup', json={'username': 'topics-admin', 'password': 'temporary-topics-tests'}).is_success
        fx = Fixture(api, warehouse)
        with fx.store.transaction() as db:
            for source, group in [('bi', 'team'), ('other', 'other-group')]:
                db.execute('INSERT INTO sources(id,name,kind,root,groups_json) VALUES(?,?,?,?,?)',
                           (source, '报表来源-' + source, 'file', str(tmp_path / source), encoded([group])))
                db.execute('''INSERT INTO kp_ingestion_configs(source_id,provider,config,interval_seconds,
                    schedule_enabled,next_due,actor_id) VALUES(?,'metabase','{}',3600,0,0,'fixture')''', (source,))
        fx.add('ec_gmv', name='电商 GMV', measure='order_amt', formula='SUM(order_amt)',
               lineage={'filters': ['order_create_type <> 10'], 'grain': '商品行', 'unit': '元', 'event_time': 'order_time'})
        fx.add('ec_valid_order_cnt', name='电商有效订单量', measure='order_no', formula='COUNT(DISTINCT order_no)')
        fx.add('basket-code', name='客单价', formula='SUM(pay_amt) / COUNT(DISTINCT order_no)')
        fx.add('cold-room', name='仓库温差', formula='MAX(t) - MIN(t)')
        fx.add('orders', name='实时gmv-国家 · orders', measure='orders', formula='COUNT(DISTINCT order_no)',
               card=3680, title='实时gmv-国家')
        fx.add('country', name='实时gmv-国家 · gmv_cny', measure='gmv_cny', formula='SUM(pay_amount_cny)',
               card=3680, index=1, title='实时gmv-国家', sql='SELECT SUM(pay_amount_cny) FROM t WHERE paid=1')
        for i, (key, label) in enumerate([('placed', '下单订单数'), ('paid', '支付订单数'), ('valid', '有效交易订单数')]):
            title = '每日下单、支付与有效订单'
            fx.add(key, name=title + ' · ' + label, title=title, card=3598, index=i,
                   measure=label, formula='result.' + label)
        fx.add('whole', name='当日有效订单量（合计）', card=3710)
        fx.add('direct', name='实时成交订单数 · 今日成交订单数', measure='今日成交订单数',
               formula='today_detail.valid_order_cnt', card=400, title='实时成交订单数')
        fx.add('basket', name='客单价', measure='per_customer_amount', card=820,
               formula='SUM(pay_amount) / COUNT(DISTINCT user_id)')
        fx.add('day', name='当日GMV', measure='order_fee', formula='SUM(order_fee)', card=7,
               sql="-- WHERE imaginary = 42\nSELECT SUM(order_fee) FROM t WHERE root_order_no IS NULL AND enabled=1")
        fx.add('refund', name='退款金额', measure='已完成退款金额', formula='SUM(refund_amount)', card=9005)
        fx.add('retired', name='已退出的 GMV', measure='gmv', formula='SUM(order_amt)', card=8, archived=True)
        fx.add('private', name='隔离客户成本', measure='客户成本', formula='SUM(cost)', card=811, source='other')
        yield fx


def test_selected_output_classification_and_domain_wide_coverage(bench):
    directory = bench.topics()
    groups = {topic['name']: topic for topic in directory['items']}
    assert directory['coverage'] == {'total': 15, 'grouped': 12, 'unassigned': 1, 'unidentified': 1, 'archived': 1}
    assert directory['total'] == len(groups)
    assert sum(item['count'] for item in groups.values()) == 15
    expected = {'GMV': ['ec_gmv', 'country', 'day'], '有效单量': ['ec_valid_order_cnt', 'direct', 'valid'],
                '退款金额': ['refund'], '待归组': ['orders'], '待识别来源': ['whole'], '历史归档': ['retired'],
                '下单订单数': ['placed'], '支付订单数': ['paid'], '客单价': ['basket', 'basket-code'], '仓库温差': ['cold-room']}
    for name, keys in expected.items():
        group = groups[name]
        assert {item['id'] for item in bench.group(group['id'])['items']} == {bench.ids[k] for k in keys}
        assert group['count'] == group['pending'] == len(keys)
    assert '有效订单数' in groups['有效单量']['aliases']
    basket = bench.group(groups['客单价']['id'])['items']
    assert {r['formula'].split('DISTINCT ')[1] for r in basket} == {'order_no)', 'user_id)'}
    assert bench.detail('country')['topic_id'] == 'gmv'
    assert bench.detail('orders')['topic_id'] == 'unassigned'


@pytest.mark.parametrize('query,source,status', [
    ('#3680', 'bi', 'pending'), ('交易专题看板', '', ''), ('有效订单数', '', ''), ('', 'code_metric', 'pending'),
    ('当日', '', 'pending'), ('隔离客户成本', '', ''), ('', '', 'hold')])
def test_search_scope_totals_and_both_paginations(bench, query, source, status):
    args = {'q': query, 'status': status, 'source_id': source}
    all_groups = bench.topics(**args)
    assert sum(t['count'] for t in all_groups['items']) == all_groups['coverage']['total']
    visited = set()
    for page, topic in enumerate(all_groups['items'], 1):
        one = bench.get('/topics', **args, page=page, page_size=1)
        assert one['items'] == [topic] and one['total'] == all_groups['total']
        for n in range(1, topic['count'] + 1):
            group = bench.group(topic['id'], **args, page=n, page_size=1)
            row, = group['items']
            assert group['total'] == topic['count'] and row['id'] not in visited
            visited.add(row['id'])
        assert not bench.group(topic['id'], **args, page=topic['count'] + 1, page_size=1)['items']
    assert len(visited) == all_groups['coverage']['total']


def test_evidence_preview_full_detail_history_and_stale_review_cursor(bench):
    page = {r['id']: r for r in bench.group('gmv')['items']}
    sample = page[bench.ids['day']]
    assert 'root_order_no IS NULL' in sample['filter_summary'] and 'imaginary' not in sample['filter_summary']
    assert 'order_create_type <> 10' in page[bench.ids['ec_gmv']]['filter_summary']
    assert all(r['trial']['binding'] is None for r in page.values())
    detail = bench.detail('day')
    assert detail['filter_analysis']['rules'] and detail['evidence'][0]['external_key'] == 'card-7.json'
    assert detail['history'] == [] and 'evidence' not in sample
    response = bench.decide('day', 'hold')
    assert response.status_code == 200, response.text
    assert bench.group('gmv', status='hold')['total'] == 1
    before = bench.detail('day')
    with bench.store.transaction() as db:
        db.execute("UPDATE kp_metric_governance_items SET content_hash=? WHERE id=?", ('f' * 64, before['id']))
    after = bench.detail('day')
    assert after['review_status'] == 'pending' and after['review_version'] == before['review_version'] == 1
    assert after['history'] == bench.get('/candidates/' + before['id'] + '/history')['items']
    assert len(after['history']) == 1 and bench.group('gmv', status='hold')['total'] == 0


def test_partial_filter_keeps_literals_and_selected_mbql_predicate():
    summary, _ = page_facts({}, "SELECT 'WHERE fake' AS label FROM t WHERE region='A  B' GROUP BY region", None)
    assert "region='A  B'" in summary and 'fake' not in summary
    clause = ['count-where', {}, ['=', {}, ['field', {}, 'channel'], '门店']]
    summary, _ = page_facts({'formula': clause}, None, '["not-null",["field",{},"paid_at"]]')
    assert 'paid_at IS NOT NULL' in summary and 'channel = "门店"' in summary
    summary, _ = page_facts({}, "SELECT 'WHERE predicate=1", None)
    assert '未定位' in summary and 'predicate' not in summary


def test_ambiguous_amount_names_domain_and_archived_last_member(bench):
    bench.add('count-gmv', name='GMV', measure='gmv', formula='COUNT(DISTINCT buyer_id)', card=971)
    assert bench.detail('count-gmv')['topic_id'] == 'unassigned'
    bench.add('temp-food', name='仓库温差', formula='MAX(t)-MIN(t)', lineage={'domain': '食品'})
    assert bench.detail('temp-food')['topic_id'] != bench.detail('cold-room')['topic_id']
    with bench.store.transaction() as db:
        db.execute('INSERT INTO kp_metric_intake_inactive VALUES(?)', (bench.ids['refund'],))
    assert bench.group('refund_amount')['items'] == []
    assert bench.detail('refund')['topic_id'] == 'archived'


def test_hidden_sources_and_cookie_write_authority(bench):
    assert bench.api.get(ROOT + '/candidates/' + bench.ids['private']).status_code == 404
    assert not bench.topics(source_id='other')['items']
    assert bench.api.post('/api/users', json={'username': 'topic-reader', 'password': 'temp-topic-reader',
                                              'role': 'reader', 'groups': ['team']}).is_success
    with TestClient(bench.app, headers={'Origin': 'http://testserver'}) as reader:
        assert reader.get(ROOT + '/topics').status_code == 401
        assert reader.post('/api/login', json={'username': 'topic-reader', 'password': 'temp-topic-reader'}).is_success
        assert reader.get(ROOT + '/topics').status_code == 403
    body = bench.body('gmv', 'rename', name='交易总额')
    with bench.store.transaction() as db:
        db.execute('UPDATE users SET api_hash=? WHERE username=?', (token_hash('fixture-review-key'), 'topics-admin'))
    keyed = bench.api.post(ROOT + '/topics/gmv/changes', headers={'Authorization': 'Bearer fixture-review-key'}, json=body)
    assert keyed.status_code == 403
    bench.add('hidden-gmv', name='gmv', measure='gmv', formula='SUM(amount)', card=810, source='other')
    assert bench.change('gmv', body).status_code == 403
    with bench.store.transaction() as db:
        db.execute("UPDATE sources SET enabled=0 WHERE id='bi'")
    assert bench.api.get(ROOT + '/candidates/' + bench.ids['day']).status_code == 404
    assert bench.group('gmv')['total'] == 1


def test_move_rename_split_merge_preserve_source_and_decision_versions(bench):
    moved = bench.decide('orders', 'move', topic_name='跨境订单量')
    assert moved.status_code == 200, moved.text
    orders_topic = moved.json()['topic_id']
    assert bench.detail('orders')['topic_id'] == orders_topic and bench.group('unassigned')['total'] == 0
    rename = bench.body(orders_topic, 'rename', name='跨境下单量')
    renamed = bench.change(orders_topic, rename)
    assert renamed.is_success and bench.change(orders_topic, rename).json() == renamed.json()
    assert bench.change(orders_topic, rename | {'name': '其他名称'}).status_code == 409
    assert bench.detail('orders')['topic_name'] == '跨境下单量'
    assert orders_topic in {t['id'] for t in bench.topics(q='跨境订单量')['items']}
    assert bench.detail('orders')['review_version'] == 1
    assert bench.store.one('SELECT topic_name FROM kp_mw_topic_assignments WHERE item_id=?',
                           (bench.ids['orders'],))['topic_name'] == '跨境下单量'
    split = bench.body('gmv', 'split', item_ids=[bench.ids['country']], topic_name='跨境成交额')
    result = bench.change('gmv', split)
    assert result.is_success, result.text
    split_topic = result.json()['topic']['id']
    assert bench.change('gmv', split).json() == result.json()
    assert bench.detail('country')['review_version'] == 1 and bench.group('gmv')['total'] == 2
    merge = bench.body(split_topic, 'merge', target_id='gmv', target_revision=bench.group('gmv')['topic']['revision'])
    result = bench.change(split_topic, merge)
    assert result.is_success, result.text
    assert bench.change(split_topic, merge).json() == result.json()
    assert bench.group('gmv')['total'] == 3 and len(bench.detail('country')['history']) == 2
    assert bench.detail('country')['review_version'] == 2
    bench.add('new-intake', name='跨境成交额', measure='跨境成交额', formula='SUM(amt)', card=900)
    assert bench.detail('new-intake')['topic_id'] == 'gmv'


def test_manual_move_survives_reimport_but_not_replacement_of_the_selected_output(bench):
    moved = bench.decide('orders', 'move', topic_name='国家维度下单量')
    assert moved.is_success, moved.text
    key = bench.ids['orders']
    bench.add('orders', card=3680, title='实时gmv-国家', name='实时gmv-国家 · orders',
              measure='orders', formula='COUNT(DISTINCT platform_order_no)')
    revised = bench.detail('orders')
    assert revised['id'] == key and revised['topic_id'] == moved.json()['topic_id']
    assert revised['review_status'] == 'pending' and revised['review_version'] == 1
    bench.add('orders', card=3680, title='实时gmv-国家', name='实时gmv-国家 · gmv_cny',
              measure='gmv_cny', formula='SUM(pay_amount_cny)')
    replaced = bench.detail('orders')
    assert replaced['id'] == key and replaced['topic_id'] == 'gmv'
    assert replaced['review_version'] == 1 and replaced['history'][0]['action'] == 'move'


def test_rename_compares_member_versions_and_rolls_back_batch_failure(bench, monkeypatch):
    stale = bench.body('gmv', 'rename', name='商品交易总额')
    assert bench.decide('country', 'hold').is_success
    assert bench.change('gmv', stale).status_code == 409
    fresh = bench.body('gmv', 'rename', name='商品交易总额')
    with bench.store.transaction() as db:
        db.execute("UPDATE kp_ingestion_objects SET revision_id='newer' WHERE id='bi-card-7'")
    assert bench.change('gmv', fresh).status_code == 409
    with bench.store.transaction() as db:
        db.execute("UPDATE kp_ingestion_objects SET revision_id='revision-1' WHERE id='bi-card-7'")
    body = bench.body('gmv', 'split', item_ids=[bench.ids['day'], bench.ids['country']], topic_name='独立主题')
    real = bench.app.state.metric_reviews.decide_in
    calls = []

    def fail_second(*args):
        calls.append(args[2])
        if len(calls) == 2:
            raise Problem('第二条来源版本不再匹配。', 409)
        return real(*args)

    monkeypatch.setattr(bench.app.state.metric_reviews, 'decide_in', fail_second)
    assert bench.change('gmv', body).status_code == 409 and len(calls) == 2
    assert bench.group('gmv')['total'] == 3
    assert bench.detail('day')['history'] == [] and len(bench.detail('country')['history']) == 1
    assert bench.store.one('SELECT count(*) AS n FROM kp_mw_topic_changes')['n'] == 0


def test_concurrent_topic_writes_only_advance_one_revision(bench):
    first = bench.body('gmv', 'rename', name='商品交易总额')
    second = first | {'idempotency_key': 'another-topic-rename', 'name': '平台交易总额'}
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda b: bench.change('gmv', b), [first, second]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert bench.store.one("SELECT version FROM kp_mw_topic_labels WHERE topic_id='gmv'")['version'] == 1


def test_directory_scans_only_metadata_and_enriches_the_returned_page(bench, monkeypatch):
    import kgsp.metric_topics as topics

    original = bench.ids['day']
    with bench.store.transaction() as db:
        db.executemany('''INSERT INTO kp_metric_governance_items(
            id,stable_key,origin,name,definition,source_id,source_object_id,source_revision,
            evidence,usage,lineage,content_hash,created,updated)
            SELECT ?,?,origin,name,definition,source_id,source_object_id,source_revision,evidence,
                   usage,lineage,content_hash,created,updated FROM kp_metric_governance_items WHERE id=?''',
                       ((f'extra-{i}', f'metabase:bi:{10000+i}:measure:0', original) for i in range(1861)))
    connect = bench.store.connect
    reads = []

    def traced_connect():
        db = connect()
        def auth(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'kp_metric_governance_items':
                reads.append(column)
            return sqlite3.SQLITE_OK
        db.set_authorizer(auth)
        return db

    monkeypatch.setattr(bench.store, 'connect', traced_connect)
    monkeypatch.setattr(bench.gov, '_detail', lambda *_: pytest.fail('目录调用了完整详情'))
    summary = bench.topics()
    assert summary['coverage']['total'] == 1876
    assert not {'evidence', 'usage', 'definition'}.intersection(reads)
    captured = []
    page_facts = topics.page_facts

    def trace_page(lineage, sql_head, filters):
        captured.append(sql_head)
        assert len(sql_head or '') <= topics.SQL_PREVIEW and 'sql' not in lineage
        return page_facts(lineage, sql_head, filters)

    monkeypatch.setattr(topics, 'page_facts', trace_page)
    batch = bench.group('gmv', page=7, page_size=4)
    assert batch['total'] == 1864 and len(batch['items']) == len(captured) == 4
