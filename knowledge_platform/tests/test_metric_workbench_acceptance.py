"""Acceptance at the FastAPI/SQLite and browser boundaries of the metric workbench."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from threading import Barrier

import pytest

from metric_workbench_fixtures import (
    DIRECTORY, GMV_SQL, LEGACY, ORDER_TICKET, SOURCE_NAMES, USER_TICKET, WORKBENCH,
    credentials, nonce, successful, workbench,
)


def read(client, path, **params):
    return successful(client.get(WORKBENCH + path, params=params))


def candidate(client, row):
    return read(client, '/candidates/' + row['id'])


def history(client, row):
    return read(client, f"/candidates/{row['id']}/history")['items']


def standard_list(client):
    return read(client, '/standards')['items']


def standard_named(client, name):
    matches = [s for s in standard_list(client) if s['name'] == name]
    assert len(matches) == 1, (name, [(s['id'], s['name']) for s in matches])
    return matches[0]


def decision(item, action, reason, **fields):
    return {'action': action, 'reason': reason, 'expected_hash': item['content_hash'],
            'expected_version': item['review_version'], 'idempotency_key': nonce(), **fields}


def submit(client, row, body):
    return client.post(f"{WORKBENCH}/candidates/{row['id']}/decision", json=body)


def adoption(item, name, usage, **fields):
    details = {'name': name, 'usage': usage, 'definition': item['formula'], 'kind': 'unclassified',
               'unit': '元', 'grain': '所选期间合计', 'formula': item['formula'], **fields}
    return decision(item, 'adopt', '逐项核对原始卡片与统计范围', **details)


def publish_body(standard, action):
    return {'action': action, 'reason': '审核试用范围与来源版本', 'expected_version': standard['version'],
            'idempotency_key': nonce()}


def publication(client, standard, body):
    return client.post(f"{WORKBENCH}/standards/{standard['id']}/publication", json=body)


def all_pages(client, path, size, **filters):
    first = read(client, path, **filters, page=1, page_size=size)
    total = first['total']
    result = []
    for page in range(1, max(1, (total + size - 1) // size) + 1):
        part = first if page == 1 else read(client, path, **filters, page=page, page_size=size)
        assert (part['total'], part['page'], part['page_size']) == (total, page, size)
        assert len(part['items']) == min(size, max(0, total - size * (page - 1)))
        if '/candidates' in path:
            assert part['topic']['id'] == path.split('/')[2] and part['topic']['name']
        result.extend(part['items'])
    assert len({row['id'] for row in result}) == total, f'duplicate/missing entries across {path} pages'
    return result


def scalar_values(value):
    if isinstance(value, dict):
        for member in value.values():
            yield from scalar_values(member)
    elif isinstance(value, list):
        for member in value:
            yield from scalar_values(member)
    else:
        yield value


def has_values(record, *values):
    return set(values).issubset(scalar_values(record))


def has_source(refs, item):
    return any(has_values(ref, item['id'], item['content_hash']) for ref in refs)


def test_fixture_enters_via_real_intake_with_eleven_cards_and_twelve_records(workbench):
    inventory = workbench.inventory()
    expected = {
        ('a', 101, 'average_order_value'), ('a', 102, 'gmv'), ('a', 103, 'valid_order_cnt'),
        ('a', 104, 'orders'), ('a', 104, 'gmv_cny'), ('a', 105, None), ('a', 106, 'refund_amount'),
        ('a', 107, 'value'), ('b', 101, 'per_customer_amount'), ('b', 102, 'gmv'),
        ('b', 103, 'valid_order_cnt'), ('b', 104, 'gmv'),
    }
    assert set(inventory) == expected
    assert len({record['id'] for record in inventory.values()}) == len(expected)
    assert inventory['a', 104, 'orders']['source_object_id'] == inventory['a', 104, 'gmv_cny']['source_object_id']
    assert inventory['a', 105, None]['lineage']['classification'] == 'report_needs_metric_review'
    assert {row['state'] for row in inventory.values()} == {'pending_review'}


def test_full_directory_counts_pagination_search_and_measure_ownership(workbench):
    client = workbench.admin
    workbench.add_pagination_cards()
    inventory = workbench.inventory()
    assert len(inventory) == 36
    topics = all_pages(client, '/topics', 2)
    by_topic = {t['id']: t for t in topics}
    assert {'gmv', 'valid_orders', 'refund_amount', 'unidentified'} <= by_topic.keys()
    assert all(isinstance(t['aliases'], list) and all(isinstance(a, str) for a in t['aliases']) for t in topics)
    assert all(0 <= t['pending'] <= t['count'] for t in topics)
    directory = read(client, '/topics')
    assert (directory['page'], directory['page_size'], directory['total']) == (1, 25, len(topics))
    actual = {}
    for topic in topics:
        rows = all_pages(client, f"/topics/{topic['id']}/candidates", 7)
        assert len(rows) == topic['count']
        assert all(row['topic_id'] == topic['id'] and row['topic_name'] == topic['name'] for row in rows)
        assert actual.keys().isdisjoint(row['id'] for row in rows)
        actual.update((row['id'], row) for row in rows)
    assert set(actual) == {row['id'] for row in inventory.values()}
    assert all(row['review_status'] == 'pending' for row in actual.values())
    totals = directory['coverage']
    assert totals['total'] == len(actual)
    for key in ('unassigned', 'unidentified', 'archived'):
        assert totals[key] == by_topic.get(key, {}).get('count', 0)
    assert (totals['unidentified'], totals['archived']) == (1, 0)
    assert totals['grouped'] == sum(t['count'] for t in topics if t['id'] not in {'unassigned', 'unidentified', 'archived'})
    assert totals['grouped'] + totals['unassigned'] + totals['unidentified'] + totals['archived'] == len(actual)

    required = set('id name topic_id topic_name content_hash review_version origin source_id source_name formula '
                   'filter_summary grain unit time tables source_state review_status trial publication'.split())
    for row in actual.values():
        assert required <= row.keys()
        assert isinstance(row['tables'], list) and all(isinstance(table, str) for table in row['tables'])
        assert row['trial']['metric_id'] is None and row['trial']['reason'].strip()
    def topic_of(key):
        return actual[inventory[key]['id']]['topic_id']
    assert {topic_of((s, 102, 'gmv')) for s in ('a', 'b')} == {'gmv'}
    assert {topic_of((s, 103, 'valid_order_cnt')) for s in ('a', 'b')} == {'valid_orders'}
    assert topic_of(('a', 104, 'gmv_cny')) == 'gmv'
    assert topic_of(('a', 104, 'orders')) == topic_of(('a', 107, 'value')) == 'unassigned'
    assert topic_of(('a', 105, None)) == 'unidentified'
    ticket = topic_of(('a', 101, 'average_order_value'))
    assert ticket == topic_of(('b', 101, 'per_customer_amount'))
    assert by_topic[ticket]['name'] == '客单价'
    assert ticket not in {'gmv', 'valid_orders', 'refund_amount', 'unidentified', 'unassigned', 'archived'}
    assert {t['id']: t['count'] for t in topics if t['count']} == {
        'gmv': 28, 'valid_orders': 2, 'refund_amount': 1, ticket: 2, 'unassigned': 2, 'unidentified': 1,
    }
    assert ticket in {t['id'] for t in all_pages(client, '/topics', 1, q='客单价')}
    assert 'valid_orders' in {t['id'] for t in all_pages(client, '/topics', 2, q='有效单')}

    page = read(client, '/topics/gmv/candidates')
    assert len(page['items']) == page['page_size'] == 25 < page['total']
    all_gmv = all_pages(client, '/topics/gmv/candidates', 25)
    assert {r['id'] for r in all_gmv} == {r['id'] for r in actual.values() if r['topic_id'] == 'gmv'}
    filters = {'q': '分页口径', 'source_id': workbench.source_ids['a'], 'status': page['items'][0]['review_status']}
    found = all_pages(client, '/topics/gmv/candidates', 5, **filters)
    expected = {inventory['a', 201 + i, 'gmv']['id'] for i in range(24)}
    assert {row['id'] for row in found} == expected
    assert {t['id']: t['count'] for t in all_pages(client, '/topics', 2, **filters) if t['count']} == {'gmv': 24}
    assert not all_pages(client, '/topics/gmv/candidates', 5, **(filters | {'source_id': workbench.source_ids['b']}))
    assert standard_list(client) == []
    for key in (('a', 101, 'average_order_value'), ('b', 101, 'per_customer_amount'), ('a', 104, 'orders')):
        detail = candidate(client, inventory[key])
        assert detail['review_status'] == 'pending' and detail['evidence'] and 'filter_analysis' in detail
        assert detail['history'] == history(client, detail)


def test_same_name_different_denominators_adopted_and_replayed_independently(workbench):
    reviewer = workbench.user('review-tickets')
    inventory = workbench.inventory()
    expected = [('order_no', '每订单支付金额'), ('buyer_id', '每买家支付金额')]
    snapshots = [candidate(reviewer, inventory[key]) for key in
                 (('a', 101, 'average_order_value'), ('b', 101, 'per_customer_amount'))]
    assert [x['name'] for x in snapshots] == ['客单价', '客单价']
    assert len({x['id'] for x in snapshots}) == 2 and snapshots[0]['topic_id'] == snapshots[1]['topic_id']
    untouched = history(reviewer, snapshots[1])
    for index, ((denominator, name), item) in enumerate(zip(expected, snapshots), 1):
        assert f'COUNT(DISTINCT {denominator})' in item['formula']
        body = adoption(item, name, '按' + denominator + '去重')
        successful(submit(reviewer, item, body))
        standard = standard_named(reviewer, name)
        assert standard['usage'] == body['usage'] and standard['definition'] == item['formula']
        assert standard['publication']['status'] == 'draft' and has_source(standard['sources'], item)
        assert not standard['views'] and not standard['dependencies'] and standard['trial']['metric_id'] is None
        recorded = history(reviewer, item)
        assert any(has_values(event, body['reason'], item['content_hash'], 'review-tickets') for event in recorded)
        assert candidate(reviewer, item)['review_version'] > item['review_version']
        successful(submit(reviewer, item, body))
        assert history(reviewer, item) == recorded and len(standard_list(reviewer)) == index
        assert submit(reviewer, item, body | {'reason': '同一重试键更换了理由'}).status_code == 409
        if index == 1:
            assert candidate(reviewer, snapshots[1])['review_status'] == 'pending'
            assert history(reviewer, snapshots[1]) == untouched
    result = standard_list(reviewer)
    assert len({s['id'] for s in result}) == 2
    assert {s['definition'] for s in result} == {ORDER_TICKET, USER_TICKET}


def test_link_equivalent_source_and_daily_view_to_explicit_target_version(workbench):
    reviewer = workbench.user('review-links')
    rows = workbench.inventory()
    main = candidate(reviewer, rows['a', 102, 'gmv'])
    equivalent = candidate(reviewer, rows['b', 102, 'gmv'])
    daily = candidate(reviewer, rows['b', 104, 'gmv'])
    successful(submit(reviewer, main, adoption(main, '已支付 GMV', '跨来源核对订单实付')))
    standard = standard_named(reviewer, '已支付 GMV')
    original_version = standard['version']
    assert has_source(standard['sources'], main) and len(standard['sources']) == 1 and not standard['views']
    link = decision(equivalent, 'link', '两份冻结 SQL 的金额、粒度和支付筛选一致',
                    target_id=standard['id'], target_version=original_version, usage='订单实付')
    successful(submit(reviewer, equivalent, link))
    updated = standard_named(reviewer, '已支付 GMV')
    assert len(updated['sources']) == 2 and has_source(updated['sources'], equivalent) and not updated['views']
    view = decision(daily, 'view', '相同订单范围按下单日分组', target_id=updated['id'],
                    target_version=updated['version'], usage='日趋势', dimension='下单日')
    assert submit(reviewer, daily, view | {'target_version': updated['version'] + 1000}).status_code == 409
    assert candidate(reviewer, daily)['review_status'] == 'pending'
    successful(submit(reviewer, daily, view))
    final = standard_named(reviewer, '已支付 GMV')
    assert len(final['views']) == 1 and has_source(final['views'], daily)
    assert has_values(final['views'][0], '下单日')
    assert has_source(final['sources'], main) and has_source(final['sources'], equivalent)
    assert len(standard_list(reviewer)) == 1 and final['trial']['metric_id'] is None
    limited = workbench.user('links-source-a', groups=['group-a'])
    scoped = standard_list(limited)
    private_values = {equivalent['id'], daily['id'], equivalent['source_id'], daily['content_hash']}
    assert private_values.isdisjoint(scalar_values(scoped))


def test_move_create_topic_and_record_non_adoption_outcomes(workbench):
    reviewer = workbench.user('review-topics')
    rows = workbench.inventory()
    orders = candidate(reviewer, rows['a', 104, 'orders'])
    unresolved = candidate(reviewer, rows['a', 105, None])
    assert submit(reviewer, unresolved, adoption(unresolved, '未识别报表', '尚无可确认度量',
                  definition='尚无度量证据')).status_code in (409, 422)
    assert candidate(reviewer, unresolved)['review_status'] == 'pending' and not history(reviewer, unresolved)
    original = orders['topic_id']
    before = read(reviewer, '/topics')['coverage']
    body = decision(orders, 'move', '此输出计的是去重订单号', topic_name='国家维度订单数')
    successful(submit(reviewer, orders, body))
    moved = candidate(reviewer, orders)
    assert moved['topic_name'] == '国家维度订单数' and moved['topic_id'] != original
    assert moved['review_status'] == 'pending' and moved['review_version'] > orders['review_version']
    assert submit(reviewer, orders, decision(orders, 'exclude', '旧窗口的动作')).status_code == 409
    assert {r['id'] for r in all_pages(reviewer, f"/topics/{moved['topic_id']}/candidates", 2)} == {moved['id']}
    assert moved['id'] not in {r['id'] for r in all_pages(reviewer, f'/topics/{original}/candidates', 2)}
    assert read(reviewer, '/topics')['coverage']['total'] == before['total']
    other = candidate(reviewer, rows['b', 103, 'valid_order_cnt'])
    actions = [(moved, 'hold', '补充分组边界'), (other, 'conflict', '退款判断与另一来源不一致'),
               (candidate(reviewer, rows['a', 107, 'value']), 'exclude', '通用计数留在监控报表')]
    for item, action, reason in actions:
        successful(submit(reviewer, item, decision(item, action, reason)))
        refreshed = candidate(reviewer, item)
        assert refreshed['review_status'] != 'pending' and refreshed['review_version'] > item['review_version']
        assert any(has_values(event, reason, item['content_hash']) for event in history(reviewer, item))
        matching = all_pages(reviewer, f"/topics/{refreshed['topic_id']}/candidates", 3,
                             source_id=item['source_id'], status=refreshed['review_status'])
        assert {r['id'] for r in matching} == {item['id']}
    assert standard_list(reviewer) == []


def test_entire_topic_change_checks_each_source_and_replays_atomically(workbench):
    admin = workbench.admin
    partial = workbench.user('partial-topic-editor', groups=['group-a'])
    path = WORKBENCH + '/topics/gmv/changes'
    def revision(client):
        return read(client, '/topics/gmv/candidates')['topic']['revision']
    rows = workbench.inventory()
    chosen = [rows[source, 102, 'gmv'] for source in ('a', 'b')]
    initial = revision(admin)
    rename = {'action': 'rename', 'name': '部分来源擅改整体名称', 'reason': '仅一组来源可见',
              'expected_revision': revision(partial), 'idempotency_key': nonce()}
    assert partial.post(path, json=rename).status_code in (403, 404)
    assert revision(admin) == initial
    body = {'action': 'split', 'topic_name': '订单支付口径', 'item_ids': [r['id'] for r in chosen],
            'reason': '将两个汇总口径单列', 'expected_revision': initial, 'idempotency_key': nonce()}
    workbench.cards['b'][102] = ('支付 GMV', GMV_SQL + ' AND refunded = 0')
    workbench.scan('b')
    assert admin.post(path, json=body).status_code == 409
    assert all(candidate(admin, row)['topic_id'] == 'gmv' and not history(admin, row) for row in chosen)
    workbench.import_cards('b')
    assert revision(admin) != initial and admin.post(path, json=body).status_code == 409
    split = body | {'expected_revision': revision(admin), 'idempotency_key': nonce()}
    receipt = successful(admin.post(path, json=split))
    assert successful(admin.post(path, json=split)) == receipt
    after = [candidate(admin, row) for row in chosen]
    destination = after[0]['topic_id']
    assert destination != 'gmv' and {r['topic_name'] for r in after} == {'订单支付口径'}
    assert {r['id'] for r in all_pages(admin, f'/topics/{destination}/candidates', 1)} == set(split['item_ids'])
    assert all(sum(has_values(event, split['reason'], 'move') for event in history(admin, row)) == 1 for row in after)
    assert admin.post(path, json=rename | {'expected_revision': split['expected_revision']}).status_code == 409
    assert standard_list(admin) == []
    workbench.revoke('b')
    assert admin.post(path, json=split).status_code in (403, 404)


def test_cross_topic_dependencies_pin_two_explicit_revisions(workbench):
    client = workbench.admin
    rows = workbench.inventory()
    numerator = candidate(client, rows['a', 102, 'gmv'])
    denominator = candidate(client, rows['a', 104, 'orders'])
    ratio = candidate(client, rows['a', 101, 'average_order_value'])
    successful(submit(client, denominator, decision(denominator, 'move', '确认订单数主题', topic_name='订单数')))
    denominator = candidate(client, denominator)
    successful(submit(client, numerator, adoption(numerator, '实付总额', '按国家对账', kind='atomic')))
    successful(submit(client, denominator, adoption(denominator, '去重订单数', '按国家对账', kind='atomic', unit='单')))
    parents = [{k: s[k] for k in ('id', 'version')} for s in standard_list(client)]
    body = adoption(ratio, '每单实付', '使用已确认分子、分母', kind='composite',
                    formula='实付总额 / 去重订单数', dependencies=parents, unit='元/单')
    bad_ref = parents[0] | {'version': parents[0]['version'] + 1000}
    refused = submit(client, ratio, body | {'dependencies': [bad_ref, parents[1]], 'idempotency_key': nonce()})
    assert refused.status_code == 409, refused.text
    assert candidate(client, ratio)['review_status'] == 'pending'
    successful(submit(client, ratio, body))
    derived = standard_named(client, '每单实付')
    assert (derived['kind'], derived['formula']) == ('composite', body['formula'])
    assert len(derived['dependencies']) == 2
    for parent in parents:
        assert any(has_values(ref, parent['id'], parent['version']) for ref in derived['dependencies'])
    assert derived['trial']['metric_id'] is None and derived['trial']['reason']


def test_two_reviewers_racing_from_same_snapshot_commit_only_one_decision(workbench):
    left, right = (workbench.user(name) for name in ('window-one', 'window-two'))
    row = workbench.inventory()['b', 101, 'per_customer_amount']
    barrier = Barrier(2)
    def save(client, action, reason):
        snapshot = candidate(client, row)
        body = decision(snapshot, action, reason)
        barrier.wait(timeout=10)
        return submit(client, snapshot, body), body
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(save, left, 'hold', '窗口一需要补充证据')
        second = pool.submit(save, right, 'conflict', '窗口二发现定义冲突')
        attempts = [first.result(timeout=20), second.result(timeout=20)]
    assert sorted(res.status_code for res, _ in attempts) == [200, 409], [res.text for res, _ in attempts]
    winner = next(i for i, (response, _) in enumerate(attempts) if response.is_success)
    win_body, lose_body = attempts[winner][1], attempts[1 - winner][1]
    client, username = [(left, 'window-one'), (right, 'window-two')][winner]
    saved = history(workbench.admin, row)
    assert sum(has_values(event, win_body['reason'], username, row['content_hash']) for event in saved) == 1
    assert not any(has_values(event, lose_body['reason']) for event in saved)
    successful(submit(client, row, win_body))
    assert history(left, row) == history(right, row) == saved
    assert candidate(left, row)['review_version'] == candidate(right, row)['review_version']


def test_changed_source_preserves_published_snapshots_and_requires_fresh_decision(workbench):
    admin = workbench.admin
    row = workbench.inventory()['a', 102, 'gmv']
    original = candidate(admin, row)
    legacy = workbench.source_publication(row['id'])
    assert legacy['publication']['status'] == 'published'
    assert standard_list(admin) == [] and candidate(admin, row)['review_status'] == 'pending'
    adopt = adoption(original, '隔离支付总额', '已确认的旧报表口径')
    successful(submit(admin, original, adopt))
    standard = standard_named(admin, '隔离支付总额')
    successful(publication(admin, standard, publish_body(standard, 'publish')))
    reader = workbench.user('change-reader', role='reader')
    previous = standard_named(reader, '隔离支付总额')
    assert previous['publication']['status'] == 'published' and has_source(previous['sources'], original)
    current = candidate(admin, row)
    old_history = history(admin, row)
    old_sql = next(d['source_sql'] for d in successful(reader.get(DIRECTORY))['items'] if d['id'] == row['id'])
    assert old_sql == GMV_SQL
    workbench.cards['a'][102] = ('订单 GMV', GMV_SQL.replace('paid_amount', 'net_amount'))
    workbench.scan('a')
    # The source has changed even before the next governance import updates the candidate.
    obsolete = decision(current, 'hold', '仍使用旧冻结来源')
    assert submit(admin, current, obsolete).status_code == 409
    workbench.import_cards('a')
    updated = candidate(admin, row)
    assert updated['content_hash'] != original['content_hash'] and updated['review_status'] == 'pending'
    assert 'net_amount' in updated['formula'] and updated['publication']['status'] == 'published'
    assert submit(admin, original, adoption(original, '过期采纳', '旧页面提交')).status_code == 409
    replay = history(admin, row)
    # source_changed describes today's comparison; the recorded decision, actor and snapshot are immutable.
    def historical_fact(event):
        return {key: value for key, value in event.items() if key != 'source_changed'}
    replay_facts = [historical_fact(event) for event in replay]
    assert all(historical_fact(e) in replay_facts for e in old_history)
    assert any(has_values(event, adopt['reason'], original['content_hash']) for event in replay)
    visible = standard_named(reader, '隔离支付总额')
    assert visible['id'] == previous['id'] and has_source(visible['sources'], original)
    assert not has_source(visible['sources'], updated)
    entry, = (d for d in successful(reader.get(DIRECTORY))['items'] if d['id'] == row['id'])
    assert entry['content_hash'] == original['content_hash'] and entry['source_sql'] == old_sql
    assert entry['source_changed'] is True
    head = standard_named(admin, '隔离支付总额')
    revise = adoption(updated, '隔离支付净额', '新版扣减后金额', target_id=head['id'], target_version=head['version'])
    successful(submit(admin, updated, revise))
    draft = standard_named(admin, '隔离支付净额')
    assert draft['id'] == head['id'] and draft['version'] > head['version']
    assert draft['publication']['status'] == 'draft' and has_source(draft['sources'], updated)
    online = standard_named(reader, '隔离支付总额')
    assert online['version'] == previous['version'] and has_source(online['sources'], original)
    assert not has_source(online['sources'], updated) and 'net_amount' not in online['definition']


def test_out_of_scope_history_only_appears_in_archive(workbench):
    client = workbench.admin
    row = workbench.inventory()['a', 102, 'gmv']
    workbench.source_publication(row['id'])
    workbench.stale.add(('a', 102))
    workbench.sync('a')
    assert read(client, '/topics')['coverage']['archived'] == 1
    archived = all_pages(client, '/topics/archived/candidates', 2)
    assert [item['id'] for item in archived] == [row['id']]
    assert row['id'] not in {item['id'] for item in all_pages(client, '/topics/gmv/candidates', 2)}
    item = candidate(client, row)
    assert submit(client, item, adoption(item, '已归档 GMV', '已退出本轮的来源')).status_code in (403, 409)
    assert standard_list(client) == []


def test_reader_visibility_publication_version_and_retries(workbench):
    admin = workbench.admin
    reader = workbench.user('publication-reader', role='reader')
    row = candidate(admin, workbench.inventory()['b', 102, 'gmv'])
    successful(submit(admin, row, adoption(row, '支付报表 GMV', '支付侧汇总')))
    draft = standard_named(admin, '支付报表 GMV')
    assert draft['publication']['status'] == 'draft' and standard_list(reader) == []
    body = publish_body(draft, 'publish')
    assert publication(reader, draft, body).status_code == 403
    successful(publication(admin, draft, body))
    published = standard_named(reader, '支付报表 GMV')
    assert published['publication']['status'] == 'published' and has_source(published['sources'], row)
    successful(publication(admin, draft, body))
    current = standard_named(admin, '支付报表 GMV')
    assert current['version'] == published['version'] and current['publication'] == published['publication']
    revoke = publish_body(current, 'withdraw')
    assert publication(admin, current, revoke | {'expected_version': current['version'] + 100}).status_code == 409
    assert publication(reader, current, revoke).status_code == 403
    successful(publication(admin, current, revoke))
    withdrawn = standard_named(admin, '支付报表 GMV')
    assert withdrawn['publication']['status'] == 'withdrawn' and standard_list(reader) == []
    successful(publication(admin, current, revoke))
    assert standard_named(admin, '支付报表 GMV')['publication'] == withdrawn['publication']


def test_source_acl_applies_to_counts_links_history_and_replay_after_revocation(workbench):
    admin = workbench.admin
    limited = workbench.user('only-source-a', groups=['group-a'])
    both = workbench.user('both-sources')
    rows = workbench.inventory()
    private = candidate(both, rows['b', 102, 'gmv'])
    public = candidate(both, rows['a', 102, 'gmv'])
    hidden_alias = workbench.source_ids['b']
    private_body = adoption(private, '支付来源专用口径', '来源 B 可见')
    successful(submit(both, private, private_body))
    hidden_standard = standard_named(both, '支付来源专用口径')
    pub = publish_body(hidden_standard, 'publish')
    successful(publication(both, hidden_standard, pub))
    assert candidate(limited, public)['id'] == public['id']
    topics = read(limited, '/topics')
    assert topics['coverage']['total'] == sum(source == 'a' for source, _, _ in rows)
    allowed = all_pages(limited, '/topics/gmv/candidates', 1)
    assert {v['id'] for v in allowed} == {public['id'], rows['a', 104, 'gmv_cny']['id']}
    forbidden_filter = limited.get(WORKBENCH + '/topics', params={'source_id': hidden_alias})
    if forbidden_filter.status_code == 200:
        assert forbidden_filter.json()['coverage']['total'] == 0 and not any(t['count'] for t in forbidden_filter.json()['items'])
    else:
        assert forbidden_filter.status_code in (403, 404)
    link = decision(public, 'link', '选择另一个来源下的目标', target_id=hidden_standard['id'],
                    target_version=standard_named(both, '支付来源专用口径')['version'], usage='核对')
    assert submit(limited, public, link).status_code in (403, 404)
    assert candidate(both, public)['review_status'] == 'pending'
    for viewer in [limited, both]:
        if viewer is both:
            assert candidate(viewer, private)['id'] == private['id']
            workbench.revoke('b')
        assert viewer.get(f"{WORKBENCH}/candidates/{private['id']}").status_code in (403, 404)
        assert viewer.get(f"{WORKBENCH}/candidates/{private['id']}/history").status_code in (403, 404)
        assert not any(s['id'] == hidden_standard['id'] for s in standard_list(viewer))
        assert submit(viewer, private, private_body).status_code in (403, 404)
        assert publication(viewer, hidden_standard, pub).status_code in (403, 404)


def test_writes_require_interactive_reviewer_including_replays(workbench):
    admin = workbench.admin
    reader = workbench.user('governance-reader', role='reader')
    reviewer = workbench.user('interactive-reviewer')
    item = candidate(reviewer, workbench.inventory()['a', 102, 'gmv'])
    body = adoption(item, '互动审核的金额', '支付订单')
    anonymous = workbench.client()
    assert submit(anonymous, item, body).status_code == 401
    assert submit(reader, item, body).status_code == 403
    token = successful(admin.post('/api/semantic/v1/access-tokens', json={'name': '验收只读', 'days': 1}))['token']
    key = 'synthetic-reviewer-' + nonce()
    with workbench.app.state.store.transaction() as db:
        db.execute('UPDATE users SET api_hash=? WHERE username=?',
                   (sha256(key.encode()).hexdigest(), 'interactive-reviewer'))
    successful(submit(reviewer, item, body))
    standard = standard_named(reviewer, '互动审核的金额')
    pub = publish_body(standard, 'publish')
    for bearer in (token, key):
        bearer_client = workbench.client()
        bearer_client.headers['Authorization'] = 'Bearer ' + bearer
        assert submit(bearer_client, item, body).status_code == 403
        assert publication(bearer_client, standard, pub).status_code == 403
    assert standard_named(admin, '互动审核的金额')['publication']['status'] == 'draft'
    assert sum(has_values(event, body['reason'], 'interactive-reviewer') for event in history(admin, item)) == 1


@pytest.mark.skipif(os.getenv('ZHOSS_RUN_BROWSER') != '1', reason='requires a built frontend and installed Chrome')
@pytest.mark.parametrize('scenario', ['review', 'relations', 'bookmarks', 'trial_entry'])
def test_metric_workbench_in_chrome(workbench, scenario):
    from chat_conversation_fixtures import run_browser, serve

    workbench.user('browser-review-a')
    workbench.user('browser-review-b')
    workbench.user('browser-reader', role='reader')
    if scenario == 'review':
        workbench.add_pagination_cards()
    rows = workbench.inventory()
    chosen = {
        'orderTicket': ('a', 101, 'average_order_value'), 'buyerTicket': ('b', 101, 'per_customer_amount'),
        'gmv': ('a', 102, 'gmv'), 'secondSource': ('b', 102, 'gmv'), 'dailyView': ('b', 104, 'gmv'),
        'orders': ('a', 104, 'orders'), 'unidentified': ('a', 105, None),
    }
    fixture = {
        'scenario': scenario, 'sourceNames': SOURCE_NAMES, 'sourceIds': workbench.source_ids,
        'candidates': {label: {key: rows[identity][key] for key in ('id', 'content_hash', 'name')}
                       for label, identity in chosen.items()},
        'logins': {name: credentials('browser-' + name) for name in ('review-a', 'review-b', 'reader')},
    }
    if scenario == 'review':
        fixture['gmvIds'] = sorted(r['id'] for (_, _, output), r in rows.items() if output in ('gmv', 'gmv_cny'))
    if scenario == 'bookmarks':
        fixture['logins']['admin'] = credentials('workbench-admin')
        for label in ('gmv', 'secondSource'):
            workbench.source_publication(fixture['candidates'][label]['id'])
        workbench.cards['a'][102] = ('订单 GMV', GMV_SQL.replace('paid_amount', 'net_amount'))
        workbench.sync('a')
        fixture['changedHash'] = workbench.inventory()['a', 102, 'gmv']['content_hash']
        fixture['standardBookmarks'] = {}
        for label, scope in [('gmv', '来源 A'), ('secondSource', '来源 B')]:
            item = candidate(workbench.admin, fixture['candidates'][label])
            name = f'{scope}支付指标'
            saved = successful(submit(workbench.admin, item, adoption(item, name, '书签核验')))
            standard = read(workbench.admin, '/standards/' + saved['standard_id'])
            published = successful(publication(workbench.admin, standard, publish_body(standard, 'publish')))
            fixture['standardBookmarks'][label] = {'id': standard['id'], 'name': name, 'version': published['version']}
    if scenario == 'trial_entry':
        # The built-in template comes from the repository contract; the sibling reports are synthetic.
        successful(workbench.admin.post(LEGACY + '/import', json={
            'include_recent_cards': False, 'include_code_metrics': True, 'idempotency_key': nonce(),
        }))
        selected, = (row for row in successful(workbench.admin.get(LEGACY))['items'] if row['stable_key'] == 'code:ec_gmv')
        fixture['candidates']['checkedGmv'] = {key: selected[key] for key in ('id', 'name', 'content_hash')}
    with serve(workbench.app) as base:
        run_browser('ui-metric-workbench.cjs', base, timeout=150,
                    ZHOSS_METRIC_FIXTURE=json.dumps(fixture, ensure_ascii=False))
