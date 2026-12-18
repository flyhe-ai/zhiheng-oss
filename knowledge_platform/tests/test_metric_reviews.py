"""Workbench review acceptance using temporary SQLite, source files, and actual interactive sessions."""
import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event

import pytest
from fastapi.testclient import TestClient

from kgsp.app import create_app
from kgsp.code_metric_intake import code_items
from kgsp.ecommerce import SOURCE_FILES
from kgsp.metric_reviews import ROOT
from kgsp.source_connectors import IntegrationCredentials
from kgsp.store import ROOT as PROJECT
from kgsp.kb.service import Problem, encoded


ORIGIN = {'Origin': 'http://testserver'}
GOVERNANCE = '/api/semantic/v1/metric-governance'
PUBLISHED_STANDARDS = ROOT + '/standards?published_only=true'
PASSWORD = 'isolated-review-password'


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def client(tmp_path, monkeypatch):
    home, source = tmp_path / 'home', tmp_path / 'fixtures'
    monkeypatch.setenv('ZHOSS_SQL_PROJECT', str(tmp_path / 'warehouse'))
    for path in SOURCE_FILES.values():
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT / path, source / path)
    app = create_app(home, run_workers=False, ecommerce_root=source, model_keyring=False,
                     integration_credentials=IntegrationCredentials(home, backend=False))
    with TestClient(app, headers=ORIGIN) as session:
        ok(session.post('/api/setup', json={'username': '主审', 'password': PASSWORD}))
        yield session


@contextmanager
def signed_in(admin, name, role='reader'):
    credentials = {'username': name, 'password': PASSWORD}
    ok(admin.post('/api/users', json=credentials | {'role': role, 'groups': ['team']}))
    with TestClient(admin.app, headers=ORIGIN) as session:
        ok(session.post('/api/login', json=credentials))
        yield session


def report(client, source, *, revision='v1', field='amount', card='42', measure='GMV', title=None, predicate='paid=1'):
    """Install one frozen scan/measure through the same intake upsert as a Metabase import."""
    store = client.app.state.store
    object_id = f'{source}/{card}'
    sql = f'SELECT SUM({field}) AS total FROM reports.orders WHERE {predicate}'
    query = {'type': 'native', 'native': {'query': sql}}
    evidence = [{'kind': 'metabase_card_definition', 'external_key': f'card-{card}.json', 'object_id': object_id,
                 'revision_id': revision, 'source_id': source, 'sha256': hashlib.sha256(sql.encode()).hexdigest(),
                 'locator': 'dataset_query', 'quote': query}]
    item = {'id': card + ':measure:0', 'name': title or f'{source} · {measure}', 'origin': 'metabase_card',
            'metric_id': None, 'source_id': source, 'source_object_id': object_id, 'source_revision': revision,
            'definition': '按订单来源计量', 'evidence': evidence, 'usage': {},
            'lineage': {'classification': 'measure', 'measure': measure, 'card_name': title or source,
                        'formula': f'SUM({field})', 'grain': 'day', 'unit': '元', 'tables': ['reports.orders'],
                        'filters': [predicate], 'event_time': 'paid_at'}}
    with store.transaction() as db:
        db.execute("INSERT OR IGNORE INTO sources(id,name,kind,root,groups_json) VALUES (?,?,'file',?,'[\"team\"]')",
                   (source, source, str(store.home / source)))
        db.execute('''INSERT OR IGNORE INTO kp_ingestion_configs(source_id,provider,config,interval_seconds,
            schedule_enabled,next_due,actor_id) VALUES (?,'metabase','{}',3600,0,0,'fixture')''', (source,))
        db.execute('''INSERT INTO kp_ingestion_objects(id,source_id,external_key,revision_id,availability)
            VALUES (?,?,?,?,'current') ON CONFLICT(id) DO UPDATE SET revision_id=excluded.revision_id''',
                   (object_id, source, f'card-{card}.json', revision))
        _, result = client.app.state.metric_governance._upsert(item, db)
    return {'id': result['id'], 'content_hash': result['content_hash'], 'source_id': source, 'name': item['name']}


def payload(row, action, key, version=0, **fields):
    result = {'action': action, 'reason': '审核冻结查询及业务范围', 'expected_version': version,
              'expected_hash': row['content_hash'], 'idempotency_key': key}
    if action == 'adopt':
        result.update(name='成交金额', usage='月度经营看板', definition='按订单来源计量', unit='元', grain='day', kind='atomic')
    return result | fields


def vote(session, row, body, **kwargs):
    return session.post(f"{ROOT}/candidates/{row['id']}/decision", json=body, **kwargs)


def standard(session, key, version=None):
    return session.get(f'{ROOT}/standards/{key}', params={'version': version} if version else {})


def publication(session, key, action, version, request_key):
    return session.post(f'{ROOT}/standards/{key}/publication', json={'action': action, 'expected_version': version,
                        'reason': '审核当前展示版本', 'idempotency_key': request_key})


def test_legacy_decision_only_history_can_open_report_and_compare_without_inventing_a_version(client):
    row = report(client, 'archived-format-source')
    with client.app.state.store.transaction() as db:
        for detail, at in [({'decision':'new_candidate'}, 1), ({'decision':'confirm_existing',
                             'reason':'当时确认的理由','content_hash':'f'*64}, 2)]:
            db.execute('INSERT INTO audit(actor,action,target,detail,created) VALUES(?,?,?,?,?)',
                       ('历史用户','metric_governance.decided',row['id'],encoded(detail),at))
    path = ROOT+'/candidates/'+row['id']
    records = ok(client.get(path+'/history'))['items']
    assert ok(client.get(path))['history'] == records
    rich, sparse = records
    assert (rich['reason'],rich['content_hash']) == ('当时确认的理由','f'*64)
    assert (sparse['action'],sparse['actor'],sparse['at']) == ('new_candidate','历史用户',1)
    assert '未单独保存理由' in sparse['reason'] and sparse['content_hash'] is None


def test_cross_source_parallel_definitions_links_views_and_pinned_online_revision(client):
    a, b, c, d = [report(client, name) for name in ('主营', '另一口径', '等价报表', '小时报表')]
    store = client.app.state.store
    active = store.one('SELECT * FROM kp_semantic_active')
    raw = store.rows('SELECT * FROM kp_metric_governance_items ORDER BY id')
    key = ok(vote(client, a, payload(a, 'adopt', 'adopt-a')))['standard_id']
    other = ok(vote(client, b, payload(b, 'adopt', 'adopt-b', definition='按退款后口径计量')))['standard_id']
    assert key != other
    assert {(s['id'], s['name'], s['topic_id']) for s in ok(client.get(ROOT + '/standards'))['items']} == {
        (key, '成交金额', 'gmv'), (other, '成交金额', 'gmv')}
    with signed_in(client, '读者') as reader:
        assert ok(reader.get(ROOT + '/standards'))['items'] == []
        assert standard(reader, key).status_code == 404
        first = ok(publication(client, key, 'publish', 1, 'pub-a'))
        assert first['version'] == 2
        link = ok(vote(client, c, payload(c, 'link', 'link-c', target_id=key, target_version=2, usage='经营域')))
        assert link['review_version'] == 1 and link['standard_version'] == 3
        assert vote(client, d, payload(d, 'view', 'old-target', target_id=key, target_version=2,
                                       dimension='小时')).status_code == 409
        ok(vote(client, d, payload(d, 'view', 'view-d', target_id=key, target_version=3, dimension='下单小时')))
        draft = ok(standard(client, key))
        assert draft['version'] == 4 and draft['publication'] == {'status': 'draft', 'version': 4, 'published_version': 2}
        assert [(r['id'], r['target_version']) for r in draft['sources']] == [(a['id'], None), (c['id'], 2)]
        assert draft['views'][0]['dimension'] == '下单小时'
        assert draft['sources'][1]['evidence'][0]['revision_id'] == 'v1'
        assert draft['filters'] == ['paid=1'] and draft['unit'] == '元' and draft['grain'] == 'day'
        assert [s['id'] for s in ok(standard(reader, key))['sources']] == [a['id']]
        assert standard(reader, key, 4).status_code == 404
        assert ok(publication(client, key, 'publish', 4, 'pub-b'))['version'] == 5
        assert ok(standard(reader, key))['views'][0]['id'] == d['id']
        assert ok(publication(client, key, 'withdraw', 5, 'pull'))['publication']['status'] == 'withdrawn'
        assert standard(reader, key, 5).status_code == 404
    assert [e['action'] for e in ok(client.get(f'{ROOT}/standards/{key}/history'))['items']] == [
        'withdraw', 'publish', 'view', 'link', 'publish', 'adopt']
    history = ok(client.get(f"{ROOT}/candidates/{c['id']}/history"))['items']
    assert (history[0]['target_version'], history[0]['standard_version'], history[0]['content_hash']) == (2, 3, c['content_hash'])
    assert history[0]['actor'] == '主审' and history[0]['scope'] == '经营域'
    assert store.rows('SELECT * FROM kp_metric_governance_items ORDER BY id') == raw
    assert store.one('SELECT * FROM kp_semantic_active') == active


def test_published_only_uses_live_snapshots_and_their_downstreams(client):
    base = report(client, '成交来源')
    upstream = ok(vote(client, base, payload(base, 'adopt', 'base')))['standard_id']
    ok(publication(client, upstream, 'publish', 1, 'publish-base'))
    dependency = {'kind': 'derived', 'formula': '成交金额 * 2', 'dependencies': [{'id': upstream, 'version': 2}]}
    source = report(client, '报表来源', predicate='paid=1')
    key = ok(vote(client, source, payload(source, 'adopt', 'initial', name='上架口径', **dependency)))['standard_id']
    ok(publication(client, key, 'publish', 1, 'publish-metric'))
    published_analysis = ok(standard(client, key))['filter_analysis']

    rescanned = report(client, '报表来源', revision='v2', predicate='net_paid=1')
    ok(vote(client, rescanned, payload(rescanned, 'adopt', 'revise', 1, name='修订草稿',
                                       target_id=key, target_version=2)))
    pending = report(client, '待审来源')
    draft = ok(vote(client, pending, payload(pending, 'adopt', 'pending', name='未上架口径', **dependency)))['standard_id']

    with TestClient(client.app) as guest:
        assert guest.get(PUBLISHED_STANDARDS).status_code == 401
    with signed_in(client, '目录审核', 'reviewer') as reviewer, signed_in(client, '目录读者') as reader:
        default = ok(reviewer.get(ROOT + '/standards'))
        assert ok(reviewer.get(ROOT + '/standards?published_only=false')) == default
        working = {item['id']: item for item in default['items']}
        assert (working[key]['version'], working[key]['kind'], working[key]['filters']) == (3, 'atomic', ['net_paid=1'])
        assert [entry['id'] for entry in working[upstream]['downstreams']] == [draft]
        for session in (reviewer, reader):
            catalog = ok(session.get(PUBLISHED_STANDARDS))
            items = {item['id']: item for item in catalog['items']}
            assert set(items) == {upstream, key}
            live = items[key]
            assert (live['name'], live['kind'], live['formula']) == ('上架口径', 'derived', '成交金额 * 2')
            assert live['version'] == 2 and live['publication'] == {'status': 'published', 'version': 2, 'published_version': 2}
            assert live['filters'] == ['paid=1'] and live['filter_analysis'] == published_analysis
            assert live['sources'][0]['content_hash'] == source['content_hash']
            assert live['trial']['binding'] is None and live['trial']['reason']
            assert items[upstream]['downstreams'] == [
                {'id': key, 'name': '上架口径', 'version': 2, 'dependency_version': 2}]
            assert all(value not in encoded(catalog) for value in (draft, '未上架口径', '修订草稿', 'net_paid=1'))

        ok(publication(client, key, 'withdraw', 3, 'withdraw-live-under-draft'))
        for session in (reviewer, reader):
            base_only, = ok(session.get(PUBLISHED_STANDARDS))['items']
            assert base_only['id'] == upstream and base_only['downstreams'] == []
        ok(publication(client, upstream, 'withdraw', 2, 'withdraw-published'))
        for session in (reviewer, reader):
            assert ok(session.get(PUBLISHED_STANDARDS))['items'] == []


def test_re_adoption_preserves_equivalence_on_rename_and_reopens_associations_on_filter_change(client):
    a, b, c = [report(client, name) for name in ('主源', '等价来源', '按日视图')]
    key = ok(vote(client, a, payload(a, 'adopt', 'base')))['standard_id']
    ok(vote(client, b, payload(b, 'link', 'same-source', target_id=key, target_version=1)))
    ok(vote(client, c, payload(c, 'view', 'same-view', target_id=key, target_version=2, dimension='自然日')))
    # Display-only rename, including a re-scanned card with the identical frozen query.
    a2 = report(client, '主源', revision='v2', title='重命名主卡片')
    ok(vote(client, a2, payload(a2, 'adopt', 'rename', 1, target_id=key, target_version=3, name='经营成交额')))
    renamed = ok(standard(client, key))
    assert [s['id'] for s in renamed['sources']] == [a['id'], b['id']]
    assert [(v['id'], v['dimension']) for v in renamed['views']] == [(c['id'], '自然日')]
    assert renamed['pending_relations'] == []
    ok(publication(client, key, 'publish', 4, 'online-rename'))
    a3 = report(client, '主源', revision='v3', title='重命名主卡片', predicate='paid=1 AND test_order=0')
    ok(vote(client, a3, payload(a3, 'adopt', 'changed-filter', 2, name='经营成交额', target_id=key, target_version=5)))
    draft = ok(standard(client, key))
    assert [s['id'] for s in draft['sources']] == [a['id']] and draft['views'] == []
    assert [(p['id'], p['relation'], p['review_version'], p['previous_version']) for p in draft['pending_relations']] == [
        (b['id'], 'link', 1, 5), (c['id'], 'view', 1, 5)]
    assert all(p['review_status'] == 'pending' and p['evidence'] for p in draft['pending_relations'])
    with client.app.state.store.connect() as db:
        states = client.app.state.metric_reviews.states(db)
        assert states[b['id']]['status'] == states[c['id']]['status'] == 'pending'
        assert states[b['id']]['version'] == states[c['id']]['version'] == 2
    events = ok(client.get(f"{ROOT}/candidates/{b['id']}/history"))['items']
    assert [event['action'] for event in events] == ['target_revised', 'link']
    assert (events[0]['target_version'], events[0]['standard_version']) == (5, 6)
    with signed_in(client, '旧版读者') as reader:
        old = ok(standard(reader, key))
        assert old['version'] == 5 and len(old['sources']) == 2 and len(old['views']) == 1
        assert old['filters'] == ['paid=1'] and draft['filters'] != old['filters']
    assert vote(client, b, payload(b, 'link', 'stale-reconfirm', 1, target_id=key, target_version=6)).status_code == 409
    ok(vote(client, b, payload(b, 'link', 'reconfirm', 2, target_id=key, target_version=6)))
    refreshed = ok(standard(client, key))
    assert [s['id'] for s in refreshed['sources']] == [a['id'], b['id']]
    assert [s['id'] for s in refreshed['pending_relations']] == [c['id']]
    assert [(s['id'], s['review_version']) for s in ok(standard(client, key, 5))['sources']] == [(a['id'], 2), (b['id'], 1)]


def test_source_change_before_and_after_intake_and_withdrawal_over_new_draft(client):
    a = report(client, '对账来源')
    key = ok(vote(client, a, payload(a, 'adopt', 'accept')))['standard_id']
    ok(publication(client, key, 'publish', 1, 'original'))
    with client.app.state.store.transaction() as db:
        db.execute("UPDATE kp_ingestion_objects SET revision_id='v2' WHERE source_id=?", (a['source_id'],))
    assert vote(client, a, payload(a, 'hold', 'obsolete', 1)).status_code == 409
    assert ok(standard(client, key))['sources'][0]['source_changed']
    changed = report(client, '对账来源', revision='v2', field='net_amount')
    assert changed['id'] == a['id'] and changed['content_hash'] != a['content_hash']
    assert vote(client, a, payload(a, 'hold', 'oldhash', 1)).status_code == 409
    assert vote(client, changed, payload(changed, 'hold', 'oldcursor')).status_code == 409
    reopened = ok(client.get(f"{ROOT}/candidates/{a['id']}"))
    assert (reopened['review_version'], reopened['review_status']) == (1, 'pending')
    ok(vote(client, changed, payload(changed, 'adopt', 'revised', 1, definition='按净额计量', target_id=key, target_version=2)))
    with signed_in(client, '历史读者') as reader:
        online = ok(standard(reader, key))
        assert online['version'] == 2 and online['sources'][0]['formula'] == 'SUM(amount)'
        withdrawal = ok(publication(client, key, 'withdraw', 3, 'withdraw-old'))
        assert (withdrawal['withdrawn_version'], withdrawal['publication']['status']) == (2, 'draft')
        assert standard(reader, key).status_code == 404
        assert ok(standard(client, key))['sources'][0]['formula'] == 'SUM(net_amount)'
        assert ok(publication(client, key, 'publish', 4, 'publish-new'))['version'] == 5
        assert ok(standard(reader, key))['definition'] == '按净额计量'
    original = ok(client.get(f"{ROOT}/candidates/{a['id']}/history"))['items'][-1]
    assert original['snapshot']['filters'] == ['paid=1'] and original['snapshot']['source_revision'] == 'v1'
    assert original['content_hash'] == a['content_hash'] and original['source_changed']


def test_primary_revision_never_overwrites_a_newer_independent_review(client):
    a, b = report(client, '月度统计'), report(client, '月度明细')
    key = ok(vote(client, a, payload(a, 'adopt', 'monthly')))['standard_id']
    ok(vote(client, b, payload(b, 'link', 'bound', target_id=key, target_version=1)))
    separate = ok(vote(client, b, payload(b, 'adopt', 'separate', 1, usage='独立场景')))['standard_id']
    ok(vote(client, a, payload(a, 'adopt', 'recalculate', 1, target_id=key, target_version=2, formula='SUM(net_amt)')))
    record = ok(standard(client, key))
    assert [p['id'] for p in record['pending_relations']] == [b['id']]
    assert ok(standard(client, separate))['sources'][0]['id'] == b['id']
    detail = ok(client.get(f"{ROOT}/candidates/{b['id']}"))
    assert (detail['review_status'], detail['review_version']) == ('adopted', 2)
    assert [e['action'] for e in detail['history']] == ['adopt', 'link']
    ok(client.patch('/api/ingestion/sources/月度明细', json={
        'enabled': True, 'groups': ['other'], 'schedule_enabled': False, 'interval_seconds': 3600}))
    assert ok(standard(client, key))['pending_relations'] == []
    assert b['id'] not in encoded(ok(standard(client, key)))


def test_permissions_redact_hidden_relations_derived_formulas_history_and_exact_retries(client):
    a = report(client, '普通来源')
    b = report(client, '敏感来源', field='private_amount')
    v = report(client, '敏感来源', card='43', field='private_hour')
    secret = report(client, '敏感来源', card='44', field='private_total')
    downstream = report(client, '普通来源', card='45', measure='退款金额')
    key = ok(vote(client, a, payload(a, 'adopt', 'public')))['standard_id']
    link = payload(b, 'link', 'private-link', target_id=key, target_version=1, reason='敏感来源依据')
    ok(vote(client, b, link))
    ok(vote(client, v, payload(v, 'view', 'private-view', target_id=key, target_version=2, dimension='保密维度')))
    secret_id = ok(vote(client, secret, payload(secret, 'adopt', 'private-std', name='内部计算基础')))['standard_id']
    dep_id = ok(vote(client, downstream, payload(downstream, 'adopt', 'formula', kind='derived',
        formula='内部计算基础 * 2', dependencies=[{'id': secret_id, 'version': 1}])))['standard_id']
    assert ok(standard(client, secret_id))['downstreams'][0]['id'] == dep_id
    ok(publication(client, key, 'publish', 3, 'publish-public'))
    policy = {'enabled': True, 'groups': ['restricted'], 'schedule_enabled': False, 'interval_seconds': 3600}
    ok(client.patch('/api/ingestion/sources/敏感来源', json=policy))
    visible = ok(client.get(ROOT + '/standards'))
    assert [s['id'] for s in visible['items']] == [key]
    assert [r['id'] for r in visible['items'][0]['sources']] == [a['id']] and visible['items'][0]['views'] == []
    encoded_visible = encoded(visible)
    assert all(s not in encoded_visible for s in ('敏感来源', '保密维度', '内部计算基础', b['id'], secret_id, dep_id))
    assert ok(client.get(PUBLISHED_STANDARDS))['items'] == visible['items']
    assert standard(client, secret_id).status_code == standard(client, dep_id).status_code == 404
    assert vote(client, b, link).status_code == 404
    assert publication(client, key, 'publish', 3, 'publish-public').status_code == 404
    assert '敏感来源' not in encoded(ok(client.get(f'{ROOT}/standards/{key}/history')))
    assert ok(client.get(f"{ROOT}/candidates/{downstream['id']}/history"))['items'] == []
    assert client.get(f"{ROOT}/candidates/{b['id']}/history").status_code == 404
    with signed_in(client, '限定读者') as reader:
        public = ok(standard(reader, key))
        assert [x['id'] for x in public['sources']] == [a['id']]
        assert ok(reader.get(PUBLISHED_STANDARDS))['items'] == [public]


def test_derived_dependencies_pin_versions_and_reject_transitive_cycles(client):
    a = report(client, '成交额来源')
    b = report(client, '退款来源', measure='退款金额')
    c = report(client, '复合来源', measure='客单价')
    key = ok(vote(client, a, payload(a, 'adopt', 'a')))['standard_id']
    assert vote(client, b, payload(b, 'adopt', 'no-dependencies', kind='derived', formula='成交额*2')).status_code == 422
    ok(publication(client, key, 'publish', 1, 'publish-a'))
    old_ref = payload(b, 'adopt', 'stale-dependency', kind='derived', formula='成交额*2', dependencies=[{'id': key, 'version': 1}])
    assert vote(client, b, old_ref).status_code == 409
    second = ok(vote(client, b, old_ref | {'dependencies': [{'id': key, 'version': 2}]}))['standard_id']
    third = ok(vote(client, c, payload(c, 'adopt', 'upstream-b', kind='composite', formula='退款金额/成交额',
                    dependencies=[{'id': second, 'version': 1}, {'id': key, 'version': 2}])))['standard_id']
    assert ok(standard(client, third))['trial']['metric_id'] is None
    cyclic = payload(a, 'adopt', 'cycle', 1, target_id=key, target_version=2, kind='derived',
                     formula='复合结果', dependencies=[{'id': third, 'version': 1}])
    assert vote(client, a, cyclic).status_code == 409
    assert vote(client, a, cyclic | {'dependencies': [{'id': key, 'version': 2}]}).status_code == 409
    assert ok(standard(client, key))['version'] == 2
    assert {x['id'] for x in ok(standard(client, key))['downstreams']} == {second, third}
    ok(publication(client, second, 'publish', 1, 'publish-b'))
    assert publication(client, third, 'publish', 1, 'changed-upstream').status_code == 409
    with signed_in(client, '依赖读者') as reader:
        assert ok(standard(reader, second))['dependencies'][0]['version'] == 2
        ok(publication(client, key, 'withdraw', 2, 'pull-a'))
        assert standard(reader, second).status_code == 404


def test_actions_require_interactive_current_reviewer_and_preserve_legacy_records(client):
    a = report(client, '历史来源')
    legacy = f"{GOVERNANCE}/{a['id']}"
    ok(client.post(legacy + '/decision', json={'expected_hash': a['content_hash'], 'decision': 'new_candidate',
                                               'reason': '原审核说明'}))
    ok(client.post(legacy + '/publish', json={'expected_hash': a['content_hash'], 'expected_version': 0, 'reason': '原发布说明'}))
    store = client.app.state.store
    old_release = store.one('SELECT * FROM kp_metric_directory_releases')
    old_review = store.one('SELECT * FROM kp_metric_governance_items WHERE id=?', (a['id'],))
    result = ok(client.get(ROOT + '/standards'))
    assert result['items'] == [] and result['legacy_publications'][0]['id'] == a['id']
    assert ok(client.get(PUBLISHED_STANDARDS)) == {'items': [], 'legacy_publications': []}
    with signed_in(client, '审核人', 'reviewer') as reviewer, signed_in(client, '业务读者') as reader:
        body = payload(a, 'adopt', 'attempt')
        assert vote(reader, a, body).status_code == 403
        with store.transaction() as db:
            db.execute('UPDATE users SET api_hash=? WHERE username=?', (hashlib.sha256(b'review-fixture').hexdigest(), '审核人'))
        headers = {'Authorization': 'Bearer review-fixture'}
        assert vote(reviewer, a, body, headers=headers).status_code == 403
        assert vote(reviewer, a, body | {'actor': '审批人'}).status_code == 422
        assert vote(reviewer, a, body | {'reason': '  '}).status_code == 422
        assert vote(reviewer, a, body | {'expected_version': False}).status_code == 422
        assert vote(reviewer, a, body | {'expected_hash': 'f' * 64}).status_code == 409
        assert vote(reviewer, a, body, headers={'Origin': 'https://other.invalid'}).status_code == 403
        key = ok(vote(reviewer, a, body))['standard_id']
        publish = {'action': 'publish', 'reason': '上架', 'expected_version': 1, 'idempotency_key': 'pub'}
        path = f'{ROOT}/standards/{key}/publication'
        assert reviewer.post(path, json=publish, headers=headers).status_code == 403
        assert reader.post(path, json=publish).status_code == 403
        with store.transaction() as db:
            db.execute("UPDATE users SET role='reader' WHERE username='审核人'")
        assert vote(reviewer, a, body).status_code == reviewer.post(path, json=publish).status_code == 403
        assert reviewer.get(f"{ROOT}/candidates/{a['id']}/history").status_code == 403
    versions = []
    for i, (action, expected) in enumerate([('hold', 'hold'), ('conflict', 'conflict'), ('exclude', 'excluded'), ('move', 'pending')], 1):
        fields = {'topic_name': '售后统计'} if action == 'move' else {}
        result = ok(vote(client, a, payload(a, action, action, i, **fields)))
        assert result['review_status'] == expected
        versions.append(result['review_version'])
    assert versions == [2, 3, 4, 5]
    current = ok(client.get(f"{ROOT}/candidates/{a['id']}"))
    assert (current['topic_name'], current['review_status'], current['review_version']) == ('售后统计', 'pending', 5)
    entries = ok(client.get(f"{ROOT}/candidates/{a['id']}/history"))['items']
    assert entries == current['history']
    assert [(x['kind'], x['reason']) for x in entries[-2:]] == [
        ('legacy_publication', '原发布说明'), ('legacy_decision', '原审核说明')]
    assert entries[0]['snapshot']['topic_id'] == 'gmv' and entries[0]['topic_name'] == '售后统计'
    assert store.one('SELECT * FROM kp_metric_directory_releases') == old_release
    assert store.one('SELECT * FROM kp_metric_governance_items WHERE id=?', (a['id'],)) == old_review
    assert ok(standard(client, key))['topic_id'] == 'gmv'
    assert publication(client, key, 'publish', 1, 'moved').status_code == 409


def test_replacing_an_online_snapshot_checks_grants_to_its_removed_dependency(client):
    a, b = report(client, '结算指标'), report(client, '内部基数')
    dep = ok(vote(client, b, payload(b, 'adopt', 'upstream')))['standard_id']
    ok(publication(client, dep, 'publish', 1, 'upstream-live'))
    c = report(client, '公开基数')
    public = ok(vote(client, c, payload(c, 'adopt', 'public-base', name='公开指标')))['standard_id']
    ok(publication(client, public, 'publish', 1, 'public-live'))
    body = payload(a, 'adopt', 'derived', kind='derived', formula='内部基数 * 公开指标',
                   dependencies=[{'id': dep, 'version': 2}, {'id': public, 'version': 2}])
    key = ok(vote(client, a, body))['standard_id']
    ok(publication(client, key, 'publish', 1, 'derived-live'))
    ok(vote(client, a, payload(a, 'adopt', 'revise', 1, target_id=key, target_version=2, reason='移除内部基数')))
    ok(vote(client, c, payload(c, 'adopt', 'private-draft', 1, target_id=public, target_version=2, kind='derived',
                               formula='内部基数 * 3', dependencies=[{'id': dep, 'version': 2}])))
    ok(client.patch('/api/ingestion/sources/内部基数', json={
        'enabled': True, 'groups': ['private'], 'schedule_enabled': False, 'interval_seconds': 3600}))
    assert ok(standard(client, key))['dependencies'] == []
    assert standard(client, public).status_code == 404
    with signed_in(client, '版本读者') as reader:
        for session in (client, reader):
            catalog = ok(session.get(PUBLISHED_STANDARDS))
            live, = catalog['items']
            assert (live['id'], live['version'], live['name'], live['dependencies']) == (public, 2, '公开指标', [])
            assert live['downstreams'] == []
            assert all(value not in encoded(catalog) for value in (dep, key, '内部基数'))
    assert '内部基数' not in encoded(ok(client.get(f'{ROOT}/standards/{key}/history')))
    for action in ('publish', 'withdraw'):
        assert publication(client, key, action, 3, 'protected-' + action).status_code == 404
    assert ok(standard(client, key))['publication']['published_version'] == 2


def test_atomic_idempotency_and_concurrent_candidate_target_and_publication_updates(client):
    a, b, c = [report(client, name) for name in ('来源一', '来源二', '来源三')]
    def race(left, right):
        barrier = Barrier(2)
        def run(work):
            barrier.wait(timeout=5)
            return work()
        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(run, (left, right)))
    body = payload(a, 'adopt', 'exact')
    replay = race(lambda: vote(client, a, body), lambda: vote(client, a, body))
    assert ok(replay[0]) == ok(replay[1])
    key = replay[0].json()['standard_id']
    assert vote(client, a, body | {'reason': '改变请求'}).status_code == 409
    assert vote(client, a, body | {'idempotency_key': 'different'}).status_code == 409
    linked = race(lambda: vote(client, b, payload(b, 'link', 'b', target_id=key, target_version=1)),
                  lambda: vote(client, c, payload(c, 'link', 'c', target_id=key, target_version=1)))
    assert sorted(r.status_code for r in linked) == [200, 409]
    published = race(lambda: publication(client, key, 'publish', 2, 'pub1'), lambda: publication(client, key, 'publish', 2, 'pub2'))
    assert sorted(r.status_code for r in published) == [200, 409]
    winner_key = 'pub1' if published[0].status_code == 200 else 'pub2'
    old_receipt = ok(publication(client, key, 'publish', 2, winner_key))
    ok(publication(client, key, 'withdraw', 3, 'withdraw'))
    assert ok(publication(client, key, 'publish', 2, winner_key)) == old_receipt
    assert ok(vote(client, a, body)) == replay[0].json()
    assert ok(standard(client, key))['publication']['status'] == 'withdrawn'
    with client.app.state.store.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM kp_mw_decisions').fetchone()[0] == 2
        assert db.execute('SELECT COUNT(*) FROM kp_mw_standard_revisions').fetchone()[0] == 4
        assert db.execute('SELECT COUNT(*) FROM kp_mw_review_requests').fetchone()[0] == 4


def test_logout_while_waiting_for_writer_cancels_the_inflight_decision(client, monkeypatch):
    a = report(client, '会话来源')
    store = client.app.state.store
    original = store.transaction
    waiting, release = Event(), Event()

    @contextmanager
    def gated_transaction():
        waiting.set()
        assert release.wait(5)
        with original() as db:
            yield db

    with signed_in(client, '待写审核人', 'reviewer') as reviewer:
        monkeypatch.setattr(store, 'transaction', gated_transaction)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(vote, reviewer, a, payload(a, 'hold', 'awaiting-writer'))
            try:
                assert waiting.wait(5)
                with original() as db:
                    db.execute("DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username='待写审核人')")
            finally:
                release.set()
            assert result.result(timeout=8).status_code == 401
    assert store.one('SELECT COUNT(*) AS n FROM kp_mw_decisions')['n'] == 0


@pytest.fixture
def adopted_gmv(client):
    gov = client.app.state.metric_governance
    actor = ok(client.get('/api/status'))['user']
    items, _ = code_items(gov.ecommerce, actor)
    item = next(r for r in items if r['id'] == 'ec_gmv')
    with client.app.state.store.transaction() as db:
        _, row = gov._upsert(item, db)
    lineage = item['lineage']
    assert lineage['execution_scope'] == 'existing_trial'
    spec = {'unit': lineage['unit'], 'grain': lineage['grain'], 'definition': item['definition'], 'formula': lineage['formula']}
    key = ok(vote(client, row, payload(row, 'adopt', 'exact-gmv', **spec)))['standard_id']
    return key, row, spec


def test_published_only_trial_checks_role_and_exact_standard_version(client, adopted_gmv):
    key, row, _ = adopted_gmv
    ok(publication(client, key, 'publish', 1, 'gmv-online'))
    binding = {'id': row['id'], 'content_hash': row['content_hash'], 'standard_id': key, 'standard_version': 2}
    with signed_in(client, '试算审核', 'reviewer') as reviewer, signed_in(client, '试算读者') as reader:
        eligible, = ok(reviewer.get(PUBLISHED_STANDARDS))['items']
        assert eligible['trial'] == {'metric_id': 'ec_gmv', 'binding': binding, 'reason': ''}
        read_only, = ok(reader.get(PUBLISHED_STANDARDS))['items']
        assert read_only['trial']['metric_id'] is None and read_only['trial']['binding'] is None
        assert '权限' in read_only['trial']['reason']
        other = report(client, '待上架关联')
        ok(vote(client, other, payload(other, 'link', 'link-draft', target_id=key, target_version=2)))
        for session in (reviewer, reader):
            live, = ok(session.get(PUBLISHED_STANDARDS))['items']
            assert live['version'] == 2 and [s['id'] for s in live['sources']] == [row['id']]
            assert live['trial']['metric_id'] is None and live['trial']['binding'] is None
            assert '版本' in live['trial']['reason']


def test_standard_trial_is_exactly_the_primary_approved_physical_definition(client, adopted_gmv):
    key, row, spec = adopted_gmv
    store = client.app.state.store
    actor = ok(client.get('/api/status'))['user']
    reviews = client.app.state.metric_reviews

    def validate(version, source=row['id'], sha=row['content_hash']):
        with store.connect() as db:
            return reviews.validate_trial(db, actor, key, version, source, sha)

    binding = {'id': row['id'], 'content_hash': row['content_hash'], 'standard_id': key, 'standard_version': 1}
    assert ok(standard(client, key))['trial'] == {'metric_id': 'ec_gmv', 'reason': '', 'binding': binding}
    assert validate(1) is None
    for v, source, sha in [(None, row['id'], row['content_hash']), (True, row['id'], row['content_hash']),
                           (1, 'unrelated', row['content_hash']), (1, row['id'], '0' * 64)]:
        with pytest.raises(Problem):
            validate(v, source, sha)
    for cursor, (field, value) in enumerate([('definition', '仅计算折后'), ('unit', '万元'), ('grain', 'hour'), ('formula', 'SUM(net_amt)')], 1):
        changed = spec | {field: value}
        ok(vote(client, row, payload(row, 'adopt', 'changed-' + field, cursor, target_id=key, target_version=cursor, **changed)))
        record = ok(standard(client, key))
        assert record['trial']['binding'] is None and record['trial']['reason']
        assert record['sources'][0]['trial']['metric_id'] == 'ec_gmv'
        with pytest.raises(Problem):
            validate(cursor + 1)
    ok(vote(client, row, payload(row, 'adopt', 'restore-definition', 5, target_id=key, target_version=5, **spec)))
    with pytest.raises(Problem):
        validate(1)
    assert validate(6) is None
    other = report(client, '报表')
    other_key = ok(vote(client, other, payload(other, 'adopt', 'report')))['standard_id']
    ok(vote(client, row, payload(row, 'view', 'gmv-view', 6, target_id=other_key, target_version=1, dimension='日')))
    other_standard = ok(standard(client, other_key))
    assert other_standard['views'][0]['trial']['metric_id'] == 'ec_gmv' and other_standard['trial']['metric_id'] is None
    with pytest.raises(Problem):
        validate(6)
    with store.connect() as db, pytest.raises(Problem):
        reviews.validate_trial(db, actor, other_key, 2, row['id'], row['content_hash'])


def test_optional_existing_approved_formal_revision_is_explicit_and_never_activates_release(client):
    store = client.app.state.store
    ref = json.loads(store.one("SELECT value FROM kp_settings WHERE key='seeded'")['value'])[0]['evidence_id']
    single = '/api/semantic/v1/ontology/revisions'
    draft = ok(client.post(single, json={'semantic_id': 'biz:review-fixture', 'kind': 'metric', 'name': '候选正式版',
        'definition': {'description': '按订单来源计量', 'unit': '元', 'grain': 'day', 'time': 'paid_at', 'null_policy': 'preserve'},
        'evidence_ids': [ref]}))
    a = report(client, '可选修订来源')
    body = payload(a, 'adopt', 'formal-link', governed_revision_id=draft['id'])
    assert vote(client, a, body).status_code == 409
    ok(client.post(f"{single}/{draft['id']}/approve", json={'expected_hash': draft['content_hash'], 'reason': '审核正式指标证据'}))
    assert vote(client, a, body | {'unit': '万元'}).status_code == 409
    old_head = store.rows('SELECT * FROM kp_assertion_heads')
    active = store.one('SELECT * FROM kp_semantic_active')
    key = ok(vote(client, a, body))['standard_id']
    formal = ok(standard(client, key))['governed_revision']
    assert formal == {'id': draft['id'], 'semantic_id': 'biz:review-fixture', 'content_hash': draft['content_hash']}
    ok(publication(client, key, 'publish', 1, 'publish-metric-only'))
    assert store.one('SELECT * FROM kp_semantic_active') == active
    assert store.rows('SELECT * FROM kp_assertion_heads') == old_head
