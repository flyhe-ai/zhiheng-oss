"""Source-scoped metric workbench directory, projected from the existing intake."""
from __future__ import annotations

import json
from collections import defaultdict
from contextvars import ContextVar

from fastapi import Query, Request

from .metric_governance import PUBLICATION_STATUS, digest
from .metric_topics_classify import LOOKUP, NAMES, SEARCH_ALIASES, SPECIAL, automatic_topic, dynamic_id, normalized
from .metric_topics_evidence import SQL_PREVIEW, analysis_summary, display, page_facts
from .metric_workbench_trials import candidate_trial
from .kb.auth import can_read
from .kb.service import Problem


ROOT = '/api/semantic/v1/metric-workbench'
ROLES = {'admin', 'reviewer'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS kp_mw_topic_assignments(
    item_id TEXT PRIMARY KEY REFERENCES kp_metric_governance_items(id),
    topic_id TEXT NOT NULL, topic_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kp_mw_topic_assignment_outputs(
    item_id TEXT PRIMARY KEY REFERENCES kp_mw_topic_assignments(item_id), output_key TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kp_mw_topic_labels(
    topic_id TEXT PRIMARY KEY, name TEXT NOT NULL, redirect TEXT, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS kp_mw_topic_aliases(
    topic_id TEXT NOT NULL REFERENCES kp_mw_topic_labels(topic_id),
    name TEXT NOT NULL, PRIMARY KEY(topic_id,name));
CREATE TABLE IF NOT EXISTS kp_mw_topic_changes(
    actor_id TEXT NOT NULL, request_key TEXT NOT NULL, payload_hash TEXT NOT NULL,
    receipt TEXT NOT NULL, PRIMARY KEY(actor_id, request_key));
'''

# Exclude source evidence, complete SQL and MBQL expressions from the directory scan.
_PROJECTION = '''
SELECT g.id
     , g.name
     , g.stable_key
     , g.origin
     , g.source_id
     , g.source_object_id
     , g.metric_id
     , g.content_hash
     , i.id IS NULL AS intake_active
     , a.topic_id AS assigned_id
     , a.topic_name AS assigned_name
     , b.output_key AS assigned_output
     , json_extract(g.lineage, '$.classification') AS classification
     , json_extract(g.lineage, '$.measure') AS measure
     , json_extract(g.lineage, '$.card_name') AS card_name
     , coalesce(json_extract(g.lineage, '$.domain'), json_extract(g.lineage, '$.business_domain')) AS domain
     , substr(json_extract(g.lineage, '$.formula'), 1, 360) AS formula_hint
     , json_extract(g.lineage, '$.dashboard_refs') AS dashboards
FROM kp_metric_governance_items g
LEFT JOIN kp_metric_intake_inactive i ON i.id = g.id
LEFT JOIN kp_mw_topic_assignments a ON a.item_id = g.id
LEFT JOIN kp_mw_topic_assignment_outputs b ON b.item_id = a.item_id'''

# The Metabase importer stores the frozen card definition first. If that anchor
# is absent, the preview stays unknown and detail searches the full evidence list.
_PAGE = f'''
SELECT g.id
     , g.name
     , g.origin
     , g.stable_key
     , g.metric_id
     , g.source_id
     , g.content_hash
     , g.source_revision
     , g.state
     , json_remove(g.lineage, '$.sql') AS lineage
     , CASE WHEN g.origin='code_metric' THEN g.evidence ELSE '[]' END AS evidence
     , i.id IS NULL AS intake_active
     , r.action
     , r.content_hash AS released_hash
     , r.version
     , CASE WHEN g.origin='code_metric' THEN substr(json_extract(g.lineage,'$.sql'),1,{SQL_PREVIEW})
            WHEN json_extract(g.evidence,'$[0].kind')='metabase_card_definition' THEN substr(coalesce(
                json_extract(g.evidence,'$[0].quote.native.query'),
                json_extract(g.evidence,'$[0].quote.stages[0].native.query'),
                CASE WHEN json_type(g.evidence,'$[0].quote.stages[0].native')='text'
                     THEN json_extract(g.evidence,'$[0].quote.stages[0].native') END),1,{SQL_PREVIEW})
       END AS sql_head
     , CASE WHEN json_extract(g.evidence,'$[0].kind')='metabase_card_definition' THEN coalesce(
                json_extract(g.evidence,'$[0].quote.query.filter'),
                json_extract(g.evidence,'$[0].quote.stages[0].filters[0]'))
       END AS mbql_filter
FROM kp_metric_governance_items g
LEFT JOIN kp_metric_intake_inactive i ON i.id=g.id
LEFT JOIN kp_metric_directory_releases r ON r.version=(
    SELECT max(version) FROM kp_metric_directory_releases WHERE item_id=g.id)
'''


def _review(state, content_hash):
    status = state['status'] if state.get('content_hash') == content_hash else 'pending'
    return {'review_version': state.get('version', 0), 'review_status': status}


def _settings(db):
    settings = {r['topic_id']: dict(r) | {'aliases': []} for r in db.execute('SELECT * FROM kp_mw_topic_labels')}
    for r in db.execute('SELECT topic_id,name FROM kp_mw_topic_aliases ORDER BY topic_id,name'):
        settings[r['topic_id']]['aliases'].append(r['name'])
    return settings


def _resolve(topic_id, name, settings):
    visited = set()
    while topic_id in settings:
        item = settings[topic_id]
        if not item['redirect']:
            return topic_id, item['name']
        if topic_id in visited:
            raise Problem('主题合并关系形成循环，请核对操作记录。', 409)
        visited.add(topic_id)
        topic_id = item['redirect']
        name = settings.get(topic_id, {}).get('name') or NAMES.get(topic_id, name)
    return topic_id, name


def _output_key(row):
    # The importer addresses report outputs by position. Keep a move when the
    # same output is revised, but never inherit it on a different selected output.
    output = row['measure'] if row['origin'] == 'metabase_card' else row['metric_id'] or row['stable_key']
    return digest([row['origin'], row['source_id'], row['source_object_id'], output])


def _member(record, settings):
    row = dict(record)
    row['natural'] = automatic_topic(row)
    key, name = row['natural']
    row['manual'] = (key not in {'archived', 'unidentified'} and bool(row['assigned_id'])
                     and (row['assigned_output'] is None or row['assigned_output'] == _output_key(row)))
    if row['manual']:
        key, name = row['assigned_id'], row['assigned_name']
    row['topic_id'], row['topic_name'] = _resolve(key, name, settings)
    return row


def _one_member(db, item_id):
    record = db.execute(_PROJECTION + ' WHERE g.id=?', (item_id,)).fetchone()
    if not record:
        raise Problem('候选不存在。', 404)
    return _member(record, _settings(db))


def _topic_reason(row):
    key = row['topic_id']
    if key == 'archived':
        return '来源已移出本轮采集范围。'
    if key == 'unidentified':
        return '来源尚未提取到可核对的独立度量。'
    if row['manual']:
        return '审核人已为该来源的选中度量指定主题。'
    if key == 'unassigned':
        return '现有输出名称和计算表达式不足以确认业务主题。'
    selected = row['name'] if row['origin'] == 'code_metric' else row['measure']
    return '依据来源度量「' + str(selected) + '」及其冻结定义推荐归组。'


def _source_names(db, actor):
    names = {r['id']: r['name'] for r in db.execute('''
        SELECT s.id,s.name,s.groups_json FROM sources s
        JOIN kp_ingestion_configs c ON c.source_id=s.id WHERE s.enabled=1''') if can_read(actor, r)}
    if 'team' in actor['groups']:
        names[None] = '代码定义'
    return names


def _revision(key, name, rows, settings):
    members = sorted((r['id'], r['content_hash'], r['review_version']) for r in rows)
    return digest([key, name, settings.get(key, {}).get('version', 0), members])


def _alias_names(key, rows, settings):
    aliases = dict.fromkeys(SEARCH_ALIASES.get(key, ()))
    aliases.update(dict.fromkeys(settings.get(key, {}).get('aliases', ())))
    if key in NAMES:
        aliases[NAMES[key]] = None
    # Retain searchable original business names after a manual rename/merge.
    for row in rows:
        natural_id, natural_name = row['natural']
        if _resolve(natural_id, natural_name, settings)[0] == key:
            aliases[natural_name] = None
    aliases.pop(rows[0]['topic_name'], None)
    return list(aliases)


def _matches(row, terms, status, source_id, topic_words):
    if status and status != 'all' and row['review_status'] != status:
        return False
    if source_id and source_id != 'all' and source_id not in (row['source_id'], row['origin']):
        return False
    if not terms:
        return True
    card_id = ''
    if row['origin'] == 'metabase_card':
        card_id = '卡 #' + row['stable_key'].split(':')[2] if row['stable_key'].count(':') >= 2 else ''
    dashboards = [r.get('dashboard_name') for r in json.loads(row['dashboards'] or '[]') if isinstance(r, dict)]
    words = (row['id'], row['name'], row['stable_key'], card_id, row['source_name'],
             row['metric_id'], row['measure'], row['domain'], *dashboards)
    haystack = topic_words + '\n' + '\n'.join(normalized(w) for w in words if w)
    return all(term in haystack for term in terms)


class MetricTopics:
    def __init__(self, app, store, governance):
        self.app, self.store, self.governance = app, store, governance
        self.batch_destination = ContextVar('metric_topic_batch_destination', default=None)
        with store.connect() as db:
            db.executescript(SCHEMA)

    @property
    def reviews(self):
        return getattr(self.app.state, 'metric_reviews', None)

    def _inventory(self, db, actor, *, include_hidden=False):
        names = _source_names(db, actor)
        states = self.reviews.states(db) if self.reviews else {}
        settings = _settings(db)
        query = _PROJECTION
        params = []
        if not include_hidden:
            params = [key for key in names if key is not None]
            placeholders = ','.join('?' for _ in params) or 'NULL'
            query += f' WHERE (g.source_id IN ({placeholders}) OR (g.source_id IS NULL AND ?))'
            params.append(None in names)
        groups = defaultdict(list)
        for record in db.execute(query + ' ORDER BY g.origin, g.name COLLATE NOCASE, g.id', params):
            row = _member(record, settings)
            row.update(source_name=names.get(row['source_id']),
                       visible=row['source_id'] in names, **_review(states.get(row['id'], {}), row['content_hash']))
            groups[row['topic_id']].append(row)
        return groups, settings

    def topic_for(self, db, row):
        # Resolve on the caller's connection, including its uncommitted moves.
        member = _one_member(db, row['id'])
        return member['topic_id'], member['topic_name']

    def _destination(self, db, actor, topic_id, topic_name):
        name = (topic_name or '').strip()
        if bool(topic_id) == bool(name):
            raise Problem('请选择现有主题或填写新主题名称。', 422)
        bound = self.batch_destination.get()
        if bound and bound[0] is db and bound[1] == (topic_id, name):
            return bound[2]
        groups, settings = self._inventory(db, actor)
        if topic_id:
            if topic_id == 'unassigned':
                return topic_id, SPECIAL[topic_id]
            if topic_id in SPECIAL or topic_id not in groups:
                raise Problem('目标主题不存在或当前不可用。', 404)
            return topic_id, groups[topic_id][0]['topic_name']
        if len(name) > 200 or normalized(name) in {*SPECIAL, *(normalized(v) for v in SPECIAL.values())}:
            raise Problem('请使用有效的业务主题名称。', 422)
        word = normalized(name)
        matches = [(k, rows[0]['topic_name']) for k, rows in groups.items()
                   if word == normalized(rows[0]['topic_name']) or
                   word in {normalized(a) for a in settings.get(k, {}).get('aliases', ())}]
        if len(matches) > 1:
            raise Problem('多个主题同名，请按主题标识选择。', 409)
        if matches:
            return matches[0]
        key = LOOKUP.get(normalized(name)) or dynamic_id(name)
        key, result = _resolve(key, NAMES.get(key, name), settings)
        # A name-only operation must not discover or reuse a hidden manual destination.
        if key in settings and key not in groups:
            raise Problem('该名称当前不可用于新建主题。', 409)
        return key, result

    def assign(self, db, row, actor, topic_id=None, topic_name=None):
        current_actor = self.governance._reviewer(db, actor, require_session=True)
        current = self.governance._item(db, row['id'], current_actor)
        if not current['intake_active'] or current['content_hash'] != row['content_hash']:
            raise Problem('候选已变更或已移出当前范围，请刷新。', 409)
        projected = _one_member(db, row['id'])
        old_id = projected['topic_id']
        if old_id in {'unidentified', 'archived'}:
            raise Problem('该来源当前没有可归组的已识别度量。', 409)
        target, name = self._destination(db, current_actor, topic_id, topic_name)
        if target == old_id:
            raise Problem('候选已经在所选主题。', 409)
        db.execute('''INSERT INTO kp_mw_topic_assignments(item_id,topic_id,topic_name) VALUES(?,?,?)
            ON CONFLICT(item_id) DO UPDATE SET topic_id=excluded.topic_id,topic_name=excluded.topic_name''',
                   (row['id'], target, name))
        db.execute('''INSERT INTO kp_mw_topic_assignment_outputs(item_id,output_key) VALUES(?,?)
            ON CONFLICT(item_id) DO UPDATE SET output_key=excluded.output_key''', (row['id'], _output_key(projected)))
        return target, name

    def listing(self, actor, topic_id=None, *, q='', status='', source_id='', page=1, page_size=25):
        with self.store.connect() as db:
            db.execute('BEGIN')
            current = self.governance._reviewer(db, actor)
            # Preserve credential type for trial availability; identity and groups come from the DB.
            current['credential_kind'] = actor.get('credential_kind')
            groups, settings = self._inventory(db, current)
            if topic_id and topic_id not in groups and topic_id not in NAMES:
                raise Problem('主题不存在或无权访问。', 404)
            terms = [normalized(t) for t in q.split() if t]
            counts = dict.fromkeys(('total', 'grouped', 'unassigned', 'unidentified', 'archived'), 0)
            results = []
            start = (page - 1) * page_size
            for key, rows in groups.items():
                if topic_id and topic_id != key:
                    continue
                name = rows[0]['topic_name']
                aliases = _alias_names(key, rows, settings)
                words = '\n'.join(normalized(x) for x in (key, name, *aliases))
                matched = [r for r in rows if _matches(r, terms, status, source_id, words)]
                total = len(matched)
                if topic_id:
                    return {'topic': {'id': key, 'name': name, 'revision': _revision(key, name, rows, settings)},
                            'items': self._page(db, matched[start:start + page_size], current),
                            'total': total, 'page': page, 'page_size': page_size}
                if total:
                    results.append({'id': key, 'name': name, 'aliases': aliases, 'count': total,
                                    'pending': sum(r['review_status'] == 'pending' for r in matched),
                                    'revision': _revision(key, name, rows, settings)})
                    counts['total'] += total
                    counts[key if key in SPECIAL else 'grouped'] += total
            if topic_id:
                return {'topic': {'id': topic_id, 'name': NAMES[topic_id]}, 'items': [],
                        'total': 0, 'page': page, 'page_size': page_size}
            order = {'gmv': 0, 'valid_orders': 1, 'refund_amount': 2,
                     'unassigned': 4, 'unidentified': 5, 'archived': 6}
            results.sort(key=lambda t: (order.get(t['id'], 3), -t['count'], t['name'].casefold(), t['id']))
            return {'items': results[start:start + page_size], 'total': len(results), 'coverage': counts,
                    'page': page, 'page_size': page_size}

    def _page(self, db, members, actor):
        if not members:
            return []
        ids = [m['id'] for m in members]
        marks = ','.join('?' for _ in ids)
        values = {}
        for raw in db.execute(_PAGE + f' WHERE g.id IN ({marks})', ids):
            row = dict(raw)
            row.update(lineage=json.loads(row['lineage']), evidence=json.loads(row['evidence']))
            values[row['id']] = row
        catalog = None
        if any(r['origin'] == 'code_metric' and r['intake_active']
               and r['lineage'].get('execution_scope') == 'existing_trial' for r in values.values()):
            try:
                catalog = self.governance.ecommerce.catalog(actor)
            except Problem:
                catalog = {'items': []}
        items = []
        for member in members:
            row = values[member['id']]
            filters, grain = page_facts(row['lineage'], row['sql_head'], row['mbql_filter'])
            publication = {'status': PUBLICATION_STATUS[row['action']], 'version': row['version'] or 0,
                           'content_hash': row['released_hash']}
            items.append(self._candidate(row, member, actor, filters, grain, publication, catalog))
        return items

    def _candidate(self, row, member, actor, filters, grain, publication, catalog=None):
        lineage = row['lineage']
        facts = {f['key']: f['value'] for f in lineage.get('metric_evidence', [])}
        return {'id': row['id'], 'name': row['name'], 'topic_id': member['topic_id'],
                'topic_name': member['topic_name'], 'content_hash': row['content_hash'],
                'topic_reason': _topic_reason(member),
                'review_version': member['review_version'], 'review_status': member['review_status'],
                'origin': row['origin'], 'source_id': row['source_id'], 'source_name': member['source_name'],
                'stable_key': row['stable_key'], 'source_revision': row['source_revision'],
                'source_state': row['state'], 'intake_active': bool(row['intake_active']),
                'measure': display(lineage.get('measure')), 'formula': display(lineage.get('formula') or lineage.get('measure')),
                'filter_summary': filters, 'grain': display(lineage.get('grain') or facts.get('grain') or grain),
                'unit': display(lineage.get('unit') or facts.get('unit')),
                'time': display(lineage.get('event_time') or facts.get('event_time')), 'tables': lineage.get('tables') or [],
                'trial': candidate_trial(self.governance, row, actor, catalog=catalog), 'publication': publication}

    def describe(self, db, row, actor):
        current = self.governance._reviewer(db, actor)
        current['credential_kind'] = actor.get('credential_kind')
        visible = self.governance._item(db, row['id'], current)
        item = self.governance._detail(db, visible)
        member = _one_member(db, visible['id'])
        states = self.reviews.states(db) if self.reviews else {}
        member.update(source_name=_source_names(db, current)[item['source_id']],
                      **_review(states.get(item['id'], {}), item['content_hash']))
        filters = analysis_summary(item['filter_analysis'])
        view = self._candidate(item, member, current, filters, '', item['publication'])
        return view | {'definition': item['definition'], 'filter_analysis': item['filter_analysis'],
                       'evidence': item['evidence'], 'detail': {k: item[k] for k in
                       ('definition', 'metric_id', 'source_object_id', 'usage', 'lineage', 'reviewed_by', 'review_reason')},
                       'history': self.reviews.history(db, current, item['id']) if self.reviews else []}


def install_metric_topics(app, store, governance, user):
    from .metric_topics_changes import install_topic_changes

    service = MetricTopics(app, store, governance)
    app.state.metric_topics = service

    @app.get(ROOT + '/topics')
    def topics(request: Request, q: str = '', status: str = '', source_id: str = '',
               page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200)):
        return service.listing(user(request, ROLES), q=q, status=status, source_id=source_id,
                               page=page, page_size=page_size)

    @app.get(ROOT + '/topics/{topic_id}/candidates')
    def candidates(topic_id: str, request: Request, q: str = '', status: str = '', source_id: str = '',
                   page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200)):
        return service.listing(user(request, ROLES), topic_id, q=q, status=status, source_id=source_id,
                               page=page, page_size=page_size)

    @app.get(ROOT + '/candidates/{candidate_id}')
    def candidate(candidate_id: str, request: Request):
        actor = user(request, ROLES)
        with store.connect() as db:
            db.execute('BEGIN')
            return service.describe(db, {'id': candidate_id}, actor)

    install_topic_changes(app, service, user)
    return service
