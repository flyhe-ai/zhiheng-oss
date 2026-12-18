"""Cross-source business review and publication in the metric workbench."""
from __future__ import annotations

import json
import time
from typing import Annotated, Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .metric_governance import LEGACY_PUBLISH_REASON, digest
from .metric_review_standards import (REVIEW_ROLES, StandardRevisions, current_actor, decision_at, reference,
                                      source_access, source_snapshot)
from .kb.service import Problem, audit, encoded, uid


ROOT = '/api/semantic/v1/metric-workbench'
STATUS = {'adopt': 'adopted', 'link': 'linked', 'view': 'view', 'hold': 'hold', 'exclude': 'excluded',
          'conflict': 'conflict', 'move': 'pending'}

Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Version = Annotated[int, Field(strict=True, ge=1)]


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid')


class VersionRef(Payload):
    id: Key
    version: Version


class Decision(Payload):
    action: Literal['adopt', 'link', 'view', 'hold', 'exclude', 'conflict', 'move']
    reason: Note
    expected_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_version: int = Field(ge=0, strict=True)
    idempotency_key: Key
    name: Key | None = None
    usage: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] | None = None
    definition: Note | None = None
    unit: Key | None = None
    grain: Note | None = None
    kind: Literal['unclassified', 'atomic', 'derived', 'composite'] = 'unclassified'
    formula: str = Field(default='', max_length=10000)
    dependencies: list[VersionRef] = Field(default_factory=list, max_length=64)
    target_id: Key | None = None
    target_version: Version | None = None
    governed_revision_id: Key | None = None
    dimension: Note | None = None
    topic_id: Key | None = None
    topic_name: Key | None = None


class Publication(Payload):
    action: Literal['publish', 'withdraw']
    reason: Note
    expected_version: Version
    idempotency_key: Key


SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS kp_mw_decisions (
        item_id TEXT NOT NULL REFERENCES kp_metric_governance_items(id), version INTEGER NOT NULL,
        content_hash TEXT NOT NULL, source_id TEXT, action TEXT NOT NULL, status TEXT NOT NULL,
        topic_id TEXT NOT NULL, topic_name TEXT NOT NULL, snapshot TEXT NOT NULL,
        target_id TEXT, target_version INTEGER, standard_id TEXT, standard_version INTEGER, dimension TEXT, scope TEXT,
        reason TEXT NOT NULL, actor_id TEXT NOT NULL, actor TEXT NOT NULL, at REAL NOT NULL,
        PRIMARY KEY(item_id, version))''',
    '''CREATE TABLE IF NOT EXISTS kp_mw_standard_revisions (
        id TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL, status TEXT NOT NULL, published_version INTEGER,
        action TEXT NOT NULL, reason TEXT NOT NULL, actor_id TEXT NOT NULL, actor TEXT NOT NULL, at REAL NOT NULL,
        item_id TEXT, item_version INTEGER, PRIMARY KEY(id, version),
        FOREIGN KEY(item_id, item_version) REFERENCES kp_mw_decisions(item_id, version) DEFERRABLE INITIALLY DEFERRED)''',
    '''CREATE TABLE IF NOT EXISTS kp_mw_review_requests (
        actor_id TEXT NOT NULL, request_key TEXT NOT NULL, request_hash TEXT NOT NULL, receipt TEXT NOT NULL,
        PRIMARY KEY(actor_id, request_key))''',
)


class MetricReviews:
    def __init__(self, store, governance, topics, models=None):
        self.store, self.governance, self.topics = store, governance, topics
        self.revisions = StandardRevisions(governance, models)
        with store.transaction() as db:
            for statement in SCHEMA:
                db.execute(statement)

    @staticmethod
    def states(db):
        rows = db.execute('''SELECT d.item_id, d.content_hash, d.version, d.status FROM kp_mw_decisions d
            JOIN (SELECT item_id, MAX(version) AS version FROM kp_mw_decisions GROUP BY item_id) h
              ON h.item_id=d.item_id AND h.version=d.version''')
        return {r['item_id']: {k: r[k] for k in ('content_hash', 'version', 'status')} for r in rows}

    def _writer(self, db, actor):
        return actor | self.governance._reviewer(db, actor, require_session=True)

    @staticmethod
    def _receipt(db, actor, body, operation, key):
        fingerprint = digest([operation, key, body.model_dump(exclude_unset=True)])
        saved = db.execute('SELECT request_hash, receipt FROM kp_mw_review_requests WHERE actor_id=? AND request_key=?',
                           (actor['id'], body.idempotency_key)).fetchone()
        if saved and saved['request_hash'] != fingerprint:
            raise Problem('该幂等键已经用于不同请求。', 409)
        return fingerprint, json.loads(saved['receipt']) if saved else None

    @staticmethod
    def _record(db, actor, body, fingerprint, receipt, operation):
        db.execute('INSERT INTO kp_mw_review_requests(actor_id,request_key,request_hash,receipt) VALUES (?,?,?,?)',
                   (actor['id'], body.idempotency_key, fingerprint, encoded(receipt)))
        # The global operations log is admin-visible across source ACLs. Keep the
        # business reason, source and target IDs in the permission-checked ledgers.
        audit(db, actor['username'], 'metric_workbench.' + operation, fingerprint, {'action': body.action})
        return receipt

    def _guard_receipt(self, db, actor, receipt):
        if 'review_version' in receipt:
            event = decision_at(db, reference(receipt['id'], receipt['review_version']))
            self.revisions.source_row(db, actor, event)
        for id_key, version_key in (('standard_id', 'standard_version'), ('target_id', 'target_version')):
            if receipt.get(id_key):
                revision = self.revisions.revision(db, receipt[id_key], receipt[version_key])
                self.revisions.guard(db, actor, revision, full=True)
        if receipt.get('previous_published_version'):
            released = self.revisions.revision(db, receipt['id'], receipt['previous_published_version'])
            self.revisions.guard(db, actor, released, full=True)

    def _snapshot(self, db, row, topic):
        source = db.execute('SELECT name FROM sources WHERE id=?', (row['source_id'],)).fetchone()
        return source_snapshot(self.governance._detail(db, row), source['name'] if source else '代码定义', topic)

    def _adoption(self, db, actor, body, snapshot, ref, target):
        if not all((body.name, body.usage, body.definition, body.unit, body.grain)):
            raise Problem('采纳指标需要名称、适用场景、定义、单位和粒度。', 422)
        if target and ref['id'] != target['data']['sources'][0]['id']:
            raise Problem('修订标准须复核原主来源；其他等价来源可使用关联。', 409)
        key = target['id'] if target else 'std_' + uid()
        formula = body.formula.strip()
        typed = body.kind in ('derived', 'composite')
        if typed and not (body.dependencies and formula):
            raise Problem('派生、复合指标需要固定上游版本和计算公式。', 422)
        if not typed and body.dependencies:
            raise Problem('登记计算依赖须明确派生或复合类型。', 422)
        dependencies = []
        for dep in body.dependencies:
            self.revisions.writable(db, actor, dep.id, dep.version, forbidden=key, fresh=True)
            if dep.model_dump() not in dependencies:
                dependencies.append(dep.model_dump())
        data = {
            'name': body.name, 'usage': body.usage, 'definition': body.definition, 'unit': body.unit,
            'grain': body.grain, 'kind': body.kind, 'formula': formula or snapshot['formula'],
            'topic_id': snapshot['topic_id'], 'topic_name': snapshot['topic_name'],
            'sources': [ref], 'views': [], 'dependencies': dependencies,
        }
        old = target['data'] if target else {}
        semantics = ('definition', 'usage', 'unit', 'grain', 'formula', 'kind', 'dependencies')
        same_definition = bool(target) and all(data[field] == old[field] for field in semantics)
        formal_id = body.governed_revision_id
        if same_definition and 'governed_revision_id' not in body.model_fields_set and old.get('governed_revision'):
            formal_id = old['governed_revision']['id']
        data['governed_revision'] = self.revisions.bind_formal(actor, formal_id, data)
        data['pending_relations'] = list(old.get('pending_relations', []))
        if target:
            old_source = json.loads(decision_at(db, old['sources'][0])['snapshot'])
            same_source = self._same_computation(old_source, snapshot)
            if same_definition and same_source and data['governed_revision'] == old.get('governed_revision'):
                data['sources'].extend(old['sources'][1:])
                data['views'].extend(old['views'])
            else:
                for relation, refs in [('link', old['sources'][1:]), ('view', old['views'])]:
                    data['pending_relations'].extend(r | {'relation': relation, 'previous_version': target['version']}
                                                     for r in refs)
        return key, data

    @staticmethod
    def _same_computation(old, new):
        if old['content_hash'] == new['content_hash']:
            return True
        if old['origin'] != 'metabase_card' or new['origin'] != 'metabase_card':
            return False  # A changed code artifact needs confirmation against its new version.
        def physical(source):
            # Dashboard usage, labels and scan revisions can change while the exact
            # frozen dataset query, selected measure and all its physical bindings stay equal.
            query = next((r.get('quote') for r in source['evidence'] if r.get('kind') == 'metabase_card_definition'), None)
            lineage = {k: v for k, v in source['lineage'].items()
                       if k not in ('card_name', 'dashboard_refs', 'source_url', 'metric_evidence')}
            return (source['source_id'], source['source_object_id'], source['stable_key'], source['definition'],
                    lineage, query)
        previous, current = physical(old), physical(new)
        return bool(previous[-1]) and previous == current

    @staticmethod
    def _associate(body, ref, target):
        if not target:
            raise Problem('关联来源或视图需要选定目标指标及其版本。', 422)
        if body.action == 'view' and not body.dimension:
            raise Problem('分析视图需要分组维度或时间窗口。', 422)
        data = target['data']
        if ref['id'] == data['sources'][0]['id']:
            raise Problem('主采纳来源已经绑定在此标准上。', 409)
        # Supersede only this candidate's previous association. The original target and
        # its online snapshot keep the exact source and view versions confirmed there.
        data = data | {field: [r for r in data[field] if r['id'] != ref['id']] for field in ('sources', 'views')}
        data['pending_relations'] = [r for r in data.get('pending_relations', []) if r['id'] != ref['id']]
        data['views' if body.action == 'view' else 'sources'].append(ref)
        return target['id'], data

    @staticmethod
    def _reopen_relations(db, target, pending, actor, reason, at):
        for ref in pending:
            if ref['previous_version'] != target['version']:
                continue
            # A change on this standard reopens the exact former link/view only.
            # It must never overwrite a subsequent decision made on the candidate.
            db.execute('''INSERT INTO kp_mw_decisions(item_id,version,content_hash,source_id,action,status,
                topic_id,topic_name,snapshot,target_id,target_version,standard_id,standard_version,reason,actor_id,actor,at)
                SELECT d.item_id,d.version+1,d.content_hash,d.source_id,'target_revised','pending',
                       d.topic_id,d.topic_name,d.snapshot,d.standard_id,?,d.standard_id,?,?,?,?,?
                FROM kp_mw_decisions d WHERE d.item_id=? AND d.version=? AND d.standard_id=?
                  AND d.action IN ('link','view') AND NOT EXISTS
                      (SELECT 1 FROM kp_mw_decisions newer WHERE newer.item_id=d.item_id AND newer.version>d.version)''',
                (target['version'], target['version'] + 1, reason, actor['id'], actor['username'], at,
                 ref['id'], ref['version'], target['id']))

    def decide_in(self, db, actor, candidate_id, body):
        """Use the caller's write transaction (also used for atomic topic split/merge)."""
        if not isinstance(body, Decision):
            body = Decision.model_validate(body)
        actor = self._writer(db, actor)
        row = self.governance._item(db, candidate_id, actor)
        fingerprint, receipt = self._receipt(db, actor, body, 'decision', candidate_id)
        if receipt:
            self._guard_receipt(db, actor, receipt)
            return receipt
        last = db.execute('SELECT version, content_hash, action FROM kp_mw_decisions WHERE item_id=? '
                          'ORDER BY version DESC LIMIT 1', (candidate_id,)).fetchone()
        version = last['version'] if last else 0
        if body.expected_hash != row['content_hash'] or body.expected_version != version:
            raise Problem('候选来源版本或审核游标已变化，请刷新后重试。', 409)
        self.governance._check_publish_source(db, self.governance._public(row))
        topic = self.topics.topic_for(db, row)
        snapshot = self._snapshot(db, row, topic)
        ref = reference(candidate_id, version + 1)
        target = standard_id = standard_version = data = None
        if (body.target_id is None) != (body.target_version is None):
            raise Problem('目标指标 ID 与固定版本必须同时指定。', 422)
        if body.target_id:
            if body.action not in {'adopt', 'link', 'view'}:
                raise Problem('此操作不接受目标指标。', 422)
            target = self.revisions.writable(db, actor, body.target_id, body.target_version,
                fresh=body.action in {'link', 'view'}, exclude_item=candidate_id)
        if body.action in {'adopt', 'link', 'view'}:
            if (topic[0] in {'unassigned', 'unidentified', 'archived'} or not snapshot['formula']
                    or not snapshot['evidence'] or snapshot['lineage'].get('classification') == 'report_needs_metric_review'):
                raise Problem('请先确认归属主题、具体度量和来源证据。', 409)
            if body.action == 'adopt':
                if not target and last and last['action'] == 'adopt' and last['content_hash'] == row['content_hash']:
                    raise Problem('此版来源已被采纳。修订时请显式选择原标准及版本。', 409)
                standard_id, data = self._adoption(db, actor, body, snapshot, ref, target)
            else:
                if target and target['data']['topic_id'] != topic[0]:
                    raise Problem('候选与目标标准的主题不同，请先核对归组。', 409)
                standard_id, data = self._associate(body, ref, target)
            standard_version = (target['version'] if target else 0) + 1
        elif body.action == 'move':
            if bool(body.topic_id) == bool(body.topic_name):
                raise Problem('请选择目标主题或填写新主题名称。', 422)
            topic = self.topics.assign(db, row, actor, topic_id=body.topic_id, topic_name=body.topic_name)
        at = time.time()
        status = STATUS[body.action]
        db.execute('''INSERT INTO kp_mw_decisions(item_id,version,content_hash,source_id,action,status,topic_id,
            topic_name,snapshot,target_id,target_version,standard_id,standard_version,dimension,scope,
            reason,actor_id,actor,at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (candidate_id, ref['version'], row['content_hash'], row['source_id'], body.action, status, *topic,
             encoded(snapshot), body.target_id, body.target_version, standard_id, standard_version, body.dimension,
             body.usage, body.reason, actor['id'], actor['username'], at))
        if data is not None:
            self.revisions.append(db, standard_id, standard_version, data, 'draft',
                target['published_version'] if target else None, body.action, body.reason, actor, at, ref)
            if target and body.action == 'adopt':
                self._reopen_relations(db, target, data['pending_relations'], actor, body.reason, at)
        receipt = {'id': candidate_id, 'action': body.action, 'review_status': status, 'review_version': ref['version'],
                   'content_hash': row['content_hash'], 'topic_id': topic[0], 'topic_name': topic[1],
                   'target_id': body.target_id, 'target_version': body.target_version,
                   'standard_id': standard_id, 'standard_version': standard_version}
        return self._record(db, actor, body, fingerprint, receipt, 'decision')

    def publish_in(self, db, actor, key, body):
        actor = self._writer(db, actor)
        fingerprint, receipt = self._receipt(db, actor, body, 'publication', key)
        if receipt:
            self._guard_receipt(db, actor, receipt)
            return receipt
        publish = body.action == 'publish'
        head = self.revisions.writable(db, actor, key, body.expected_version, fresh=publish)
        version = head['version'] + 1
        withdrawn_version = None
        previous = head['published_version']
        if previous is not None and previous != head['version']:
            # Replacing a live older edition removes it from the reader directory,
            # even if the draft no longer references some of its protected inputs.
            self.revisions.guard(db, actor, self.revisions.revision(db, key, previous), full=True)
        if publish:
            if head['status'] == 'published':
                raise Problem('该版本已经上架。', 409)
            status, published = 'published', version
        else:
            withdrawn_version = previous
            if withdrawn_version is None:
                raise Problem('当前没有可撤下的上架版本。', 409)
            status = 'draft' if head['status'] == 'draft' else 'withdrawn'
            published = None
        self.revisions.append(db, key, version, head['data'], status, published, body.action, body.reason, actor, time.time())
        receipt = {'id': key, 'action': body.action, 'version': version, 'standard_id': key, 'standard_version': version,
                   'withdrawn_version': withdrawn_version, 'previous_published_version': previous,
                   'publication': {'status': status, 'version': version, 'published_version': published}}
        return self._record(db, actor, body, fingerprint, receipt, 'publication')

    def history(self, db, actor, candidate_id):
        actor = actor | self.governance._reviewer(db, actor)
        row = self.governance._item(db, candidate_id, actor)
        items = []
        events = db.execute('SELECT * FROM kp_mw_decisions WHERE item_id=? ORDER BY version DESC', (candidate_id,))
        for event in events:
            try:
                self.revisions.source_row(db, actor, event)
                for id_key, version_key in (('target_id', 'target_version'), ('standard_id', 'standard_version')):
                    if event[id_key]:
                        rev = self.revisions.revision(db, event[id_key], event[version_key])
                        self.revisions.guard(db, actor, rev, full=True)
            except Problem as exc:
                if exc.status in (403, 404, 409):
                    continue
                raise
            item = {k: event[k] for k in ('item_id', 'version', 'action', 'status', 'content_hash', 'actor',
                    'at', 'reason', 'topic_id', 'topic_name', 'target_id', 'target_version', 'standard_id',
                    'standard_version', 'dimension', 'scope')}
            items.append(item | {'kind': 'target_revision' if event['action'] == 'target_revised' else 'review',
                                 'snapshot': json.loads(event['snapshot']),
                                 'source_changed': row['content_hash'] != event['content_hash']})
        legacy = db.execute('''SELECT actor, detail, created FROM audit
            WHERE action='metric_governance.decided' AND target=? ORDER BY id DESC''', (candidate_id,))
        for event in legacy:
            try:
                detail = json.loads(event['detail'])
            except (TypeError, ValueError):
                detail = {}
            if not isinstance(detail, dict):
                detail = {}
            # Early decision events recorded only the decision; the current source may already be a later version.
            items.append({'kind': 'legacy_decision', 'action': detail.get('decision') or 'legacy_review',
                          'reason': detail.get('reason') or '旧版审核记录未单独保存理由。',
                          'actor': event['actor'], 'at': event['created'], 'content_hash': detail.get('content_hash')})
        if row['reviewed_by'] and not any(e['kind'] == 'legacy_decision' and e['content_hash'] == row['content_hash']
                                          for e in items):
            items.append({'kind': 'legacy_decision', 'action': 'legacy_review', 'status': row['state'], 'reason': row['review_reason'],
                          'actor': row['reviewed_by'], 'at': None, 'content_hash': row['content_hash']})
        releases = db.execute('SELECT * FROM kp_metric_directory_releases WHERE item_id=?', (candidate_id,))
        for event in releases:
            try:
                source_access(db, self.governance, actor, event['source_id'])
            except Problem as exc:
                if exc.status in (403, 404):
                    continue
                raise
            items.append({'kind': 'legacy_publication', 'version': event['version'], 'action': event['action'],
                          'actor': event['published_by'], 'reason': event['reason'] or LEGACY_PUBLISH_REASON,
                          'at': event['published_at'], 'content_hash': event['content_hash'],
                          'source_changed': event['content_hash'] != row['content_hash'],
                          'snapshot': json.loads(event['snapshot'])})
        return sorted(items, key=lambda event: event['at'] or 0, reverse=True)

    def validate_trial(self, db, actor, standard_id, version, candidate_id, candidate_hash):
        self.revisions.validate_trial(db, actor, standard_id, version, candidate_id, candidate_hash)

    def list_standards(self, db, actor, *, published_only=False):
        actor = current_actor(db, actor)
        visible = list(self.revisions.visible_heads(db, actor, published_only=published_only))
        downstreams = self.revisions.downstreams(visible)
        items = [self.revisions.project(db, actor, rev) | {'downstreams': downstreams.get(rev['id'], [])}
                 for rev in visible]
        legacy = self.governance.directory_items(actor) if not published_only and 'team' in actor['groups'] else []
        return {'items': items, 'legacy_publications': legacy}

    def get_standard(self, db, actor, key, version=None):
        actor = current_actor(db, actor)
        rev = self.revisions.visible(db, actor, key, version)
        downstreams = self.revisions.downstreams(self.revisions.visible_heads(db, actor))
        return self.revisions.project(db, actor, rev) | {'downstreams': downstreams.get(key, [])}


def install_metric_reviews(app, store, governance, topics, user):
    service = MetricReviews(store, governance, topics, getattr(app.state, 'governed_models', None))
    app.state.metric_reviews = service

    @app.post(ROOT + '/candidates/{candidate_id}/decision')
    def decide(candidate_id: str, body: Decision, request: Request):
        with store.transaction() as db:
            return service.decide_in(db, user(request, REVIEW_ROLES), candidate_id, body)

    @app.get(ROOT + '/candidates/{candidate_id}/history')
    def candidate_history(candidate_id: str, request: Request):
        actor = user(request, REVIEW_ROLES)
        with store.connect() as db:
            db.execute('BEGIN')
            return {'items': service.history(db, actor, candidate_id)}

    @app.get(ROOT + '/standards')
    def listing(request: Request, published_only: bool = False):
        actor = user(request)
        with store.connect() as db:
            db.execute('BEGIN')
            return service.list_standards(db, actor, published_only=published_only)

    @app.get(ROOT + '/standards/{key}')
    def detail(key: str, request: Request, version: int | None = None):
        actor = user(request)
        with store.connect() as db:
            db.execute('BEGIN')
            return service.get_standard(db, actor, key, version)

    @app.get(ROOT + '/standards/{key}/history')
    def standard_history(key: str, request: Request):
        actor = user(request, REVIEW_ROLES)
        with store.connect() as db:
            db.execute('BEGIN')
            return {'items': service.revisions.standard_history(db, actor, key)}

    @app.post(ROOT + '/standards/{key}/publication')
    def publication(key: str, body: Publication, request: Request):
        with store.transaction() as db:
            return service.publish_in(db, user(request, REVIEW_ROLES), key, body)

    return service
