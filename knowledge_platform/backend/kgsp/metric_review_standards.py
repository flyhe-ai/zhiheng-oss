"""Immutable workbench metric revisions and their permission-scoped projections."""
from __future__ import annotations

import json

from .metric_topics_evidence import display
from .kb.auth import can_read, principal
from .kb.service import Problem, encoded


REVIEW_ROLES = {'admin', 'reviewer'}


def current_actor(db, actor):
    row = db.execute('SELECT id, username, role, groups_json FROM users WHERE id=?', (actor['id'],)).fetchone()
    if row is None:
        raise Problem('身份已失效。', 401)
    return actor | principal(row)


def candidate_trial(governance, detail, actor):
    from .metric_workbench_trials import candidate_trial as evaluate
    return evaluate(governance, detail, actor)


def blocked(reason):
    return {'metric_id': None, 'reason': reason, 'binding': None}


def reference(key, version):
    return {'id': key, 'version': version}


def decision_at(db, ref):
    row = db.execute('SELECT * FROM kp_mw_decisions WHERE item_id=? AND version=?',
                     (ref['id'], ref['version'])).fetchone()
    if row is None:
        raise Problem('标准引用的审核版本不存在。', 409)
    return row


def source_access(db, governance, actor, source_id):
    if source_id is None:
        governance.ecommerce.authorize(actor)
        return
    source = db.execute('''SELECT s.groups_json FROM sources s JOIN kp_ingestion_configs c ON c.source_id=s.id
        WHERE s.id=? AND s.enabled=1''', (source_id,)).fetchone()
    if source is None or not can_read(actor, source):
        raise Problem('来源不存在或无权访问。', 404)


def source_snapshot(detail, source_name, topic):
    lineage = detail['lineage']
    return {key: detail[key] for key in ('id', 'stable_key', 'metric_id', 'origin', 'name', 'definition',
            'source_id', 'source_object_id', 'source_revision', 'content_hash', 'lineage', 'usage',
            'filter_analysis', 'evidence')} | {
        'source_name': source_name, 'source_state': detail['state'], 'topic_id': topic[0], 'topic_name': topic[1],
        'formula': display(lineage.get('formula') or lineage.get('measure')), 'unit': display(lineage.get('unit')),
        'grain': display(lineage.get('grain')), 'time': display(lineage.get('event_time')),
        'tables': lineage.get('tables') or [], 'filters': lineage.get('filters') or [],
    }


class StandardRevisions:
    def __init__(self, governance, models):
        self.governance = governance
        self.models = models

    @staticmethod
    def revision(db, key, version=None):
        sql = 'SELECT * FROM kp_mw_standard_revisions WHERE id=?'
        if version is None:
            row = db.execute(sql + ' ORDER BY version DESC LIMIT 1', (key,)).fetchone()
        else:
            row = db.execute(sql + ' AND version=?', (key, version)).fetchone()
        if row is None:
            raise Problem('指标或指定版本不存在，或当前不可见。', 404)
        return dict(row) | {'data': json.loads(row['data'])}

    @staticmethod
    def heads(db):
        return db.execute('SELECT id, MAX(version) AS version FROM kp_mw_standard_revisions GROUP BY id ORDER BY id')

    def source_row(self, db, actor, event):
        row = self.governance._item(db, event['item_id'], actor)
        if event['source_id'] != row['source_id']:
            source_access(db, self.governance, actor, event['source_id'])
        return row

    def check_source_version(self, db, event, row):
        if row['content_hash'] != event['content_hash']:
            raise Problem('采纳或关联的来源版本已变化，请重新审核。', 409)
        self.governance._check_publish_source(db, self.governance._public(row))

    @staticmethod
    def review_changed(db, event):
        last = db.execute('SELECT MAX(version) FROM kp_mw_decisions WHERE item_id=?', (event['item_id'],)).fetchone()[0]
        return last != event['version']

    def fresh_source(self, db, event, row):
        self.check_source_version(db, event, row)
        if self.review_changed(db, event):
            raise Problem('来源的审核结论已变化，请重新审核。', 409)

    def formal(self, actor, revision_id, *, fresh=False):
        if not self.models:
            raise Problem('正式指标修订服务不可用。', 409)
        value = (self.models.guard if fresh else self.models.get)(revision_id, dict(actor))
        if value['kind'] != 'metric' or value['state'] != 'approved':
            raise Problem('仅可关联已审核的正式指标修订。', 409)
        if not fresh:
            # Reading historical revisions allows superseded pins but still checks
            # access to the evidence for each exact formal dependency.
            pending = list(value['dependency_revisions'].values())
            seen = {revision_id}
            while pending:
                dep = pending.pop()
                if dep not in seen:
                    seen.add(dep)
                    pending.extend(self.models.get(dep, dict(actor))['dependency_revisions'].values())
        return value

    def bind_formal(self, actor, revision_id, data):
        if not revision_id:
            return None
        value = self.formal(actor, revision_id, fresh=True)
        definition = value['definition']
        if (definition.get('description'), definition.get('unit'), definition.get('grain')) != (
                data['definition'], data['unit'], data['grain']):
            raise Problem('人工定义、单位或粒度与所选正式修订不一致。', 409)
        return {'id': value['id'], 'semantic_id': value['semantic_id'], 'content_hash': value['content_hash']}

    def guard(self, db, actor, revision, *, full=False, fresh=False, exclude_item=None, forbidden=None):
        """A derived definition can itself disclose upstream inputs. Check its pinned dependency graph first."""
        visited = set()
        # Track stable metric IDs on the path, including across different revisions.
        stack = [(revision, frozenset())]
        while stack:
            rev, ancestors = stack.pop()
            key = rev['id']
            if key in ancestors or key == forbidden:
                raise Problem('指标依赖形成循环。', 409)
            token = (key, rev['version'])
            if token in visited:
                continue
            visited.add(token)
            data = rev['data']
            refs = data['sources'] + data['views'] if full else data['sources'][:1]
            for ref in refs:
                event = decision_at(db, ref)
                row = self.source_row(db, actor, event)
                if fresh and (ancestors or ref['id'] != exclude_item):
                    self.fresh_source(db, event, row)
            if full:
                for ref in data.get('pending_relations', []):
                    self.source_row(db, actor, decision_at(db, ref))
            if data.get('governed_revision'):
                binding = data['governed_revision']
                formal = self.formal(actor, binding['id'], fresh=fresh)
                if formal['content_hash'] != binding['content_hash']:
                    raise Problem('正式修订与固定版本不一致。', 409)
            for dep in data['dependencies']:
                upstream = self.revision(db, dep['id'], dep['version'])
                head = self.revision(db, dep['id'])
                if actor['role'] not in REVIEW_ROLES and head['published_version'] != dep['version']:
                    raise Problem('上游指标的指定版本当前不可见。', 404)
                if fresh and head['version'] != dep['version']:
                    raise Problem('依赖版本已变化，请重新核对计算关系。', 409)
                stack.append((upstream, ancestors | {key}))

    def visible(self, db, actor, key, version=None, *, published_only=False):
        head = self.revision(db, key)
        if published_only or actor['role'] not in REVIEW_ROLES:
            published = head['published_version']
            if published is None or (version is not None and published != version):
                raise Problem('指标或指定版本不存在，或当前不可见。', 404)
            version = published
        revision = head if version is None or version == head['version'] else self.revision(db, key, version)
        self.guard(db, actor, revision)
        return revision

    def writable(self, db, actor, key, version, *, fresh=False, exclude_item=None, forbidden=None):
        head = self.revision(db, key)
        self.guard(db, actor, head, full=True, fresh=fresh, exclude_item=exclude_item, forbidden=forbidden)
        if head['version'] != version:
            raise Problem('目标指标版本已变化，请刷新后重试。', 409)
        return head

    @staticmethod
    def append(db, key, version, data, status, published, action, reason, actor, at, ref=None):
        db.execute('''INSERT INTO kp_mw_standard_revisions
            (id, version, data, status, published_version, action, reason, actor_id, actor, at, item_id, item_version)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
            (key, version, encoded(data), status, published, action, reason, actor['id'], actor['username'], at,
             ref['id'] if ref else None, ref['version'] if ref else None))

    def _standard_trial(self, db, actor, rev, candidate_id, candidate_hash):
        data = rev['data']
        head = self.revision(db, rev['id'])
        if head['version'] != rev['version'] or rev['status'] == 'withdrawn':
            raise Problem('标准版本已更新或已撤下，请刷新试算入口。', 409)
        if data['kind'] in ('derived', 'composite') or data['dependencies']:
            raise Problem('派生或复合口径尚无独立受控计算模板。', 409)
        # A plan is bound exclusively to the adopted source. Linked reports and
        # dimensional views retain their own trial entry and never supply this plan.
        ref = data['sources'][0]
        if ref['id'] != candidate_id:
            raise Problem('试算来源与主采纳口径不匹配。', 409)
        event = decision_at(db, ref)
        if event['action'] != 'adopt' or event['content_hash'] != candidate_hash or event['standard_id'] != rev['id']:
            raise Problem('试算来源摘要或标准采纳记录不匹配。', 409)
        row = self.source_row(db, actor, event)
        self.fresh_source(db, event, row)
        source = json.loads(event['snapshot'])
        for key in ('definition', 'formula', 'unit', 'grain'):
            if not source[key] or data[key] != source[key]:
                raise Problem('标准定义、公式、单位或粒度与受控来源未完全对齐。', 409)
        if data.get('governed_revision'):
            # A separate governed query/definition may add constraints absent from the intake template.
            raise Problem('关联了独立正式修订，需为该修订单独核准试算模板。', 409)
        trial = candidate_trial(self.governance, self.governance._detail(db, row), actor)
        binding = trial.get('binding')
        if not trial['metric_id'] or not binding:
            raise Problem(trial.get('reason') or '采纳来源尚无受控试算模板。', 409)
        if binding.get('id') != candidate_id or binding.get('content_hash') != candidate_hash:
            raise Problem('受控模板与固定的候选版本不符。', 409)
        return trial | {'binding': {'id': candidate_id, 'content_hash': candidate_hash,
                                    'standard_id': rev['id'], 'standard_version': rev['version']}}

    def validate_trial(self, db, actor, standard_id, version, candidate_id, candidate_hash):
        if type(version) is not int or version < 1:
            raise Problem('标准试算需要明确的正整数修订版本。', 422)
        owns_snapshot = not db.in_transaction
        if owns_snapshot:
            db.execute('BEGIN')
        try:
            actor = current_actor(db, actor)
            revision = self.visible(db, actor, standard_id, version)
            self._standard_trial(db, actor, revision, candidate_id, candidate_hash)
        finally:
            if owns_snapshot:
                db.rollback()

    def project_source(self, db, actor, ref):
        event = decision_at(db, ref)
        row = self.source_row(db, actor, event)
        snapshot = json.loads(event['snapshot'])
        try:
            self.check_source_version(db, event, row)
        except Problem as exc:
            if exc.status != 409:
                raise
            trial = blocked(str(exc))
            changed = True
        else:
            changed = False
            trial = candidate_trial(self.governance, self.governance._detail(db, row), actor)
        fields = {key: event[key] for key in ('dimension', 'scope', 'reason', 'actor')}
        if event['target_id']:
            # A reviewer's free text may describe other sources on the selected target.
            target = self.revision(db, event['target_id'], event['target_version'])
            try:
                self.guard(db, actor, target, full=True)
            except Problem as exc:
                if exc.status not in (403, 404, 409):
                    raise
                fields = dict.fromkeys(fields)
        return snapshot | fields | {
            'review_version': event['version'], 'version': event['version'], 'relation': event['action'],
            'target_id': event['target_id'], 'target_version': event['target_version'],
            'confirmed_version': event['standard_version'], 'at': event['at'], 'source_changed': changed,
            'review_changed': self.review_changed(db, event), 'trial': trial,
        }

    def project(self, db, actor, rev):
        data = rev['data']
        result = dict(data)
        for field in ('sources', 'views'):
            items = []
            for ref in data[field]:
                try:
                    items.append(self.project_source(db, actor, ref))
                except Problem as exc:
                    if exc.status not in (403, 404):
                        raise
            result[field] = items
        result['pending_relations'] = []
        if actor['role'] in REVIEW_ROLES:
            for ref in data.get('pending_relations', []):
                try:
                    item = self.project_source(db, actor, ref)
                except Problem as exc:
                    if exc.status in (403, 404):
                        continue
                    raise
                result['pending_relations'].append(item | {'review_status': 'pending', 'previous_version': ref['previous_version']})
        primary = result['sources'][0]  # visible() guards the adopted source.
        result['dependencies'] = [dep | {'name': self.revision(db, dep['id'], dep['version'])['data']['name']}
                                  for dep in data['dependencies']]
        try:
            trial = self._standard_trial(db, actor, rev, primary['id'], primary['content_hash'])
        except Problem as exc:
            trial = blocked(str(exc))
        return result | {
            'id': rev['id'], 'version': rev['version'], 'business_status': 'confirmed',
            'publication': {'status': rev['status'], 'version': rev['version'],
                            'published_version': rev['published_version']},
            'trial': trial, 'filters': primary['filters'], 'filter_analysis': primary['filter_analysis'],
            'time': primary['time'], 'tables': primary['tables'], 'evidence': primary['evidence'],
        }

    def visible_heads(self, db, actor, *, published_only=False):
        for row in self.heads(db):
            try:
                yield self.visible(db, actor, row['id'], published_only=published_only)
            except Problem as exc:
                if exc.status not in (403, 404, 409):
                    raise

    @staticmethod
    def downstreams(visible):
        index = {}
        for rev in visible:
            for dep in rev['data']['dependencies']:
                index.setdefault(dep['id'], []).append(reference(rev['id'], rev['version']) | {
                    'name': rev['data']['name'], 'dependency_version': dep['version']})
        return index

    def standard_history(self, db, actor, key):
        actor = actor | self.governance._reviewer(db, actor)
        self.visible(db, actor, key)
        rows = db.execute('SELECT version FROM kp_mw_standard_revisions WHERE id=? ORDER BY version DESC', (key,))
        result = []
        for row in rows:
            rev = self.revision(db, key, row['version'])
            try:
                # Event reasons and snapshots can reference all participating sources.
                self.guard(db, actor, rev, full=True)
                if rev['item_id']:
                    event = decision_at(db, reference(rev['item_id'], rev['item_version']))
                    if event['target_id']:
                        self.guard(db, actor, self.revision(db, event['target_id'], event['target_version']), full=True)
                else:
                    previous = self.revision(db, key, rev['version'] - 1)
                    if previous['published_version'] is not None:
                        self.guard(db, actor, self.revision(db, key, previous['published_version']), full=True)
            except Problem as exc:
                if exc.status in (403, 404, 409):
                    continue
                raise
            result.append({k: rev[k] for k in ('version', 'action', 'actor', 'at', 'reason', 'item_id',
                                                'item_version', 'published_version')} | {
                'standard_id': key, 'publication': {'status': rev['status'], 'published_version': rev['published_version']},
            })
        return result
