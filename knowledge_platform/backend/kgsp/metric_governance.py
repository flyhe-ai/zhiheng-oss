"""Evidence-bound metric intake from code and read-only Metabase snapshots."""
from __future__ import annotations

import os
import hashlib
import json
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .code_metric_intake import code_items
from .report_measures import report_measures
from .source_connectors import normalize_dataset_query
from .metric_evidence import extract_filter_analysis, extract_metric_evidence
from .kb.auth import can_read, principal
from .kb.service import Problem, audit, encoded, uid


LEGACY_PUBLISH_REASON = '旧版上架未单独记录理由'
PUBLICATION_STATUS = {None: 'never', 'publish': 'published', 'withdraw': 'withdrawn'}


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_id: str | None = Field(default=None, max_length=100)
    recent_days: int = Field(default=90, ge=1, le=3650)
    include_code_metrics: bool = True
    include_recent_cards: bool = True
    idempotency_key: str = Field(min_length=8, max_length=100)


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_hash: str = Field(min_length=64, max_length=64)
    decision: str = Field(pattern='^(confirm_existing|new_candidate|conflict|requires_modeling|reject)$')
    reason: str = Field(min_length=1, max_length=2000)


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_hash: str = Field(min_length=64, max_length=64)


class DirectoryActionRequest(PublishRequest):
    expected_version: int = Field(ge=0, strict=True)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class MetricGovernance:
    def __init__(self, store, ecommerce, ingestion):
        self.store, self.ecommerce, self.ingestion = store, ecommerce, ingestion

    @staticmethod
    def _json(row, field, default):
        try:
            return json.loads(row[field])
        except (TypeError, ValueError, KeyError):
            return default

    def _metabase_items(self, source_id, recent_days):
        if not source_id:
            return [], {'scanned': 0, 'recent': 0, 'stale_excluded': 0, 'unknown_excluded': 0}
        source = self.store.one('SELECT * FROM sources WHERE id=?', (source_id,))
        cfg = self.store.one('SELECT * FROM kp_ingestion_configs WHERE source_id=?', (source_id,))
        if not source or not cfg or cfg['provider'] != 'metabase':
            raise Problem('指标治理来源必须是已登记的 Metabase 来源。', 400)
        if not cfg['last_run'] or cfg['error']:
            raise Problem('请先完成一次成功的来源扫描。',409)
        rows = self.store.rows('SELECT * FROM kp_ingestion_objects WHERE source_id=? ORDER BY external_key', (source_id,))
        items = []
        coverage = {}
        recent_cards = 0
        scanned = 0
        stale_excluded = 0
        unknown_excluded = 0
        dashboard_rows = {r['external_key']: r for r in rows if r['external_key'].startswith('dashboard-')}

        def timestamp(value):
            if not isinstance(value, str) or not value.strip():
                return None
            try:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc).timestamp()
            except (ValueError, OverflowError):
                return None

        cutoff = time.time() - recent_days * 86400
        for row in rows:
            if row['external_key']=='discovery-coverage.json' and row['availability']=='current':
                v=self.store.one('SELECT blob_path FROM kp_ingestion_object_versions WHERE object_id=? AND revision_id=?',(row['id'], row['revision_id']))
                coverage=json.loads(Path(v['blob_path']).read_bytes())
            if not row['external_key'].startswith('card-') or row['availability'] != 'current':
                continue
            scanned += 1
            version = self.store.one('SELECT * FROM kp_ingestion_object_versions WHERE object_id=? AND revision_id=?',
                                     (row['id'], row['revision_id']))
            if not version or not version['blob_path']:
                raise Problem('来源修订缺少卡片原件。',409)
            try:
                raw = Path(version['blob_path']).read_bytes()
                if hashlib.sha256(raw).hexdigest()!=version['content_hash']:
                    raise Problem('来源原件摘要不匹配。',409)
                value = json.loads(raw)
            except (OSError, UnicodeError, ValueError):
                raise Problem('卡片来源原件无法解析。',409) from None
            usage = value.get('usage') or {'recent_usage': None, 'recent_days': recent_days, 'evidence': []}
            usage['configured_recent_days'] = recent_days
            usage_evidence = usage.get('evidence') if isinstance(usage.get('evidence'), list) else []
            if not usage_evidence:
                usage_evidence = [
                    {'kind': 'card_last_used_at', 'value': usage.get('last_used_at')},
                    {'kind': 'dashboard_last_viewed_at', 'value': usage.get('last_viewed_at')},
                ]
            has_timestamp = False
            is_recent = False
            normalized_usage_evidence = []
            for evidence in usage_evidence:
                evidence = dict(evidence)
                event_time = timestamp(evidence.get('value'))
                evidence['recent'] = event_time >= cutoff if event_time is not None else None
                has_timestamp = has_timestamp or event_time is not None
                is_recent = is_recent or evidence['recent'] is True
                normalized_usage_evidence.append(evidence)
            usage['evidence'] = normalized_usage_evidence
            usage['recent_days'] = recent_days
            usage['recent_usage'] = True if is_recent else False if has_timestamp else None
            usage['usage_known'] = has_timestamp
            if not is_recent:
                if has_timestamp:
                    stale_excluded += 1
                else:
                    unknown_excluded += 1
                continue
            lineage = value.get('lineage') or {}
            name = value.get('name') or '未命名 Metabase 卡片'
            tables = lineage.get('tables', [])
            evidence = [{
                'kind': 'metabase_card_definition',
                'source_id': source_id, 'object_id': row['id'], 'revision_id': row['revision_id'],
                'external_key': row['external_key'], 'locator': 'dataset_query', 'sha256': version['content_hash'],
                'quote': value.get('dataset_query'),
            }]
            for usage_event in normalized_usage_evidence:
                if usage_event.get('kind') != 'dashboard_last_viewed_at' or usage_event.get('dashboard_id') is None:
                    continue
                dashboard_key = f"dashboard-{usage_event['dashboard_id']}.json"
                dashboard_row = dashboard_rows.get(dashboard_key)
                if not dashboard_row:
                    continue
                dashboard_version = self.store.one(
                    'SELECT * FROM kp_ingestion_object_versions WHERE object_id=? AND revision_id=?',
                    (dashboard_row['id'], dashboard_row['revision_id']))
                if not dashboard_version:
                    continue
                evidence.append({
                    'kind': 'metabase_dashboard_usage',
                    'source_id': source_id, 'object_id': dashboard_row['id'],
                    'revision_id': dashboard_row['revision_id'], 'external_key': dashboard_key,
                    'locator': 'last_viewed_at', 'sha256': dashboard_version['content_hash'],
                    'quote': {'dashboard_id': usage_event['dashboard_id'],
                        'dashboard_name': usage_event.get('dashboard_name'),
                        'last_viewed_at': usage_event.get('value'), 'recent': usage_event.get('recent')},
                })
            recent_cards += 1
            record = {
                'id': value.get('external_id'), 'name': name,
                'definition': value.get('description') or 'Metabase 卡片查询定义，业务口径待审核。',
                'metric_id': None, 'origin': 'metabase_card', 'evidence': evidence,
                'usage': usage, 'lineage': lineage | {
                    'dashboard_refs': value.get('dashboard_refs', []),
                    'card_name':name, 'execution_scope':'governance_only',
                    'source_url':value.get('origin'), 'excluded_source':'dwd_ec.dwd_trade_df_order_detail' in tables,
                }, 'source_id': source_id, 'source_object_id': row['id'],
                'source_revision': row['revision_id'], 'existing_state': None,
            }
            query = value.get('normalized_query') or value.get('dataset_query') or {}
            measures = report_measures(query,value.get('visualization_settings') or {})
            if not measures:
                record['lineage']['classification']='report_needs_metric_review'
                items.append(record)
            else:
                for index, m in enumerate(measures):
                    title = name if len(measures)==1 else name+' · '+m['name']
                    measure_lineage = record['lineage'] | {'classification':'measure','formula':m['expression'],
                        'measure':m['name'],'extraction':m['kind']}
                    items.append(record | {'id':str(record['id'])+':measure:'+str(index),
                        'name':title, 'lineage':measure_lineage})
        return items, {'scanned': scanned, 'recent': recent_cards, 'coverage':coverage, 'stale_excluded': stale_excluded,
                       'unknown_excluded': unknown_excluded}

    def _upsert(self, item, db):
        stable_key = (f"code:{item['id']}" if item['origin'] == 'code_metric'
                      else f"metabase:{item['source_id']}:{item['id']}")
        payload = {k: item[k] for k in ['origin', 'metric_id', 'name', 'definition', 'source_id',
                                        'source_object_id', 'source_revision', 'evidence', 'usage', 'lineage']}
        content_hash = digest(payload)
        now = time.time()
        old = db.execute('SELECT * FROM kp_metric_governance_items WHERE stable_key=?', (stable_key,)).fetchone()
        if old:
            if old['content_hash'] == content_hash:
                return 'unchanged', dict(old)
            db.execute('''UPDATE kp_metric_governance_items SET origin=?,metric_id=?,name=?,definition=?,source_id=?,
                source_object_id=?,source_revision=?,evidence=?,usage=?,lineage=?,content_hash=?,updated=?,state='pending_review',
                reviewed_by=NULL,review_reason=NULL WHERE stable_key=?''',
                (item['origin'], item['metric_id'], item['name'], encoded(item['definition']), item['source_id'],
                 item['source_object_id'], item['source_revision'], encoded(item['evidence']), encoded(item['usage']),
                 encoded(item['lineage']), content_hash, now, stable_key))
            return 'updated', {'id': old['id'], 'stable_key': stable_key, 'content_hash': content_hash}
        key = 'mgi_' + uid()
        db.execute('''INSERT INTO kp_metric_governance_items
            (id,stable_key,origin,metric_id,name,definition,source_id,source_object_id,source_revision,evidence,usage,lineage,state,content_hash,created,updated)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (key, stable_key, item['origin'], item['metric_id'], item['name'], encoded(item['definition']), item['source_id'],
             item['source_object_id'], item['source_revision'], encoded(item['evidence']), encoded(item['usage']),
             encoded(item['lineage']), 'pending_review', content_hash, now, now))
        return 'new', {'id': key, 'stable_key': stable_key, 'content_hash': content_hash}

    def _public(self, row, include_metric_evidence=False, frozen_analysis=None):
        result = dict(row) | {field: self._json(row, field, [] if field == 'evidence' else {})
                              for field in ['evidence', 'usage', 'lineage']} | {'definition': self._json(row, 'definition', row['definition'])}
        result['intake_active'] = bool(result.get('intake_active', True))
        if include_metric_evidence:
            card = next((item for item in result['evidence'] if item.get('kind') == 'metabase_card_definition'), None)
            query = card.get('quote') if card and isinstance(card.get('quote'), dict) else {}
            result['filter_analysis'] = frozen_analysis if frozen_analysis is not None else self._filter_analysis(result, query)
            if row['origin'] == 'metabase_card' and result['lineage'].get('classification') == 'measure':
                result['lineage']['metric_evidence'] = extract_metric_evidence(
                    query, result['lineage'], result['lineage'].get('formula') or result['lineage'].get('measure'))
        return result

    @staticmethod
    def _filter_analysis(item, query):
        lineage = item['lineage']
        sql = lineage.get('sql') if item['origin'] == 'code_metric' else None
        statement = projection = None
        if item['origin'] == 'code_metric' and item['stable_key'].startswith('code:sql:'):
            # SQL output candidates carry the original statement/column positions and a file digest.
            ref = next((r for r in item['evidence'] if r.get('kind') == 'warehouse_sql'
                        and r.get('locator') == item['metric_id'] and r.get('sha256')), None)
            if ref:
                base = Path(os.environ.get('ZHOSS_SQL_PROJECT', Path(__file__).resolve().parents[3]/'examples/demo/sql')).resolve()
                try:
                    path = (base / ref['path']).resolve()
                    if path.is_relative_to(base) and path.suffix.lower() == '.sql' and path.is_file():
                        raw = path.read_bytes()
                        if hashlib.sha256(raw).hexdigest() == ref['sha256']:
                            _, pos, col = item['stable_key'].rsplit(':', 2)
                            statement, projection = int(pos), int(col)
                            sql = raw.decode('utf-8-sig')
                except (OSError, KeyError, ValueError, RuntimeError):
                    pass
        return extract_filter_analysis(measure=lineage.get('formula') or lineage.get('measure'),
                                       name=lineage.get('measure'), dataset_query=query, source_sql=sql,
                                       filters=lineage.get('filters'), fields=lineage.get('fields'),
                                       statement_index=statement, projection_index=projection)

    def list(self, actor, state=None, origin=None, *, include_catalog_history=False):
        query = '''SELECT g.*, r.version AS directory_version, r.action AS directory_action, i.id IS NULL AS intake_active
            FROM kp_metric_governance_items g
            LEFT JOIN kp_metric_intake_inactive i ON i.id=g.id
            LEFT JOIN kp_metric_directory_releases r ON r.version=(
                SELECT MAX(version) FROM kp_metric_directory_releases WHERE item_id=g.id)
            WHERE (i.id IS NULL OR (? AND r.version IS NOT NULL))'''
        params = [include_catalog_history]
        if state:
            query += ' AND g.state=?'; params.append(state)
        if origin:
            query += ' AND g.origin=?'; params.append(origin)
        query += ' ORDER BY g.updated DESC, g.id'
        with self.store.connect() as db:
            db.execute('BEGIN')
            source_ids = {s['id'] for s in db.execute('SELECT id,groups_json FROM sources WHERE enabled=1')
                          if can_read(actor, s)}
            items = []
            for row in db.execute(query, params):
                if not (row['source_id'] in source_ids if row['source_id'] else 'team' in actor['groups']):
                    continue
                item = self._public(row)
                item['publication'] = {'status': PUBLICATION_STATUS[item.pop('directory_action')],
                                       'version': item.pop('directory_version') or 0}
                items.append(item)
            return {'items': items}

    @staticmethod
    def _reviewer(db, actor, *, require_session=False):
        current = db.execute('SELECT id,username,role,groups_json FROM users WHERE id=?', (actor['id'],)).fetchone()
        if current is None:
            raise Problem('身份已失效。', 401)
        if current['role'] not in {'admin', 'reviewer'}:
            raise Problem('仅审核人和管理员可操作指标治理项。', 403)
        if require_session and actor.get('credential_kind') != 'cookie':
            raise Problem('目录上下架需要审核人或管理员会话。', 403)
        return principal(current)

    def _item(self, db, key, actor):
        row = db.execute('''SELECT g.*, i.id IS NULL AS intake_active FROM kp_metric_governance_items g
            LEFT JOIN kp_metric_intake_inactive i ON i.id=g.id WHERE g.id=?''', (key,)).fetchone()
        if row is None:
            raise Problem('指标治理项不存在。', 404)
        if row['source_id']:
            source = db.execute('''SELECT s.groups_json FROM sources s
                JOIN kp_ingestion_configs c ON c.source_id=s.id WHERE s.id=? AND s.enabled=1''',
                (row['source_id'],)).fetchone()
            if source is None or not can_read(actor, source):
                raise Problem('来源不存在或无权访问。', 404)
        else:
            self.ecommerce.authorize(actor)
        return row

    def _detail(self, db, row):
        history = [dict(event) for event in db.execute('''SELECT version, action, published_by AS actor,
            COALESCE(reason, ?) AS reason, published_at AS at FROM kp_metric_directory_releases
            WHERE item_id=? ORDER BY version DESC''', (LEGACY_PUBLISH_REASON, row['id']))]
        latest = history[0] if history else {}
        publication = {'status': PUBLICATION_STATUS[latest.get('action')], 'version': latest.get('version', 0),
                       'history': history}
        frozen = None
        if history:
            frozen = db.execute('''SELECT json_extract(snapshot,'$.filter_analysis')
                FROM kp_metric_directory_releases WHERE item_id=? AND source_id IS ? AND content_hash=?
                AND json_extract(snapshot,'$.content_hash')=? AND json_type(snapshot,'$.filter_analysis')='object'
                ORDER BY version DESC LIMIT 1''',
                (row['id'], row['source_id'], row['content_hash'], row['content_hash'])).fetchone()
        return self._public(row, include_metric_evidence=True,
                            frozen_analysis=json.loads(frozen[0]) if frozen else None) | {'publication': publication}

    def detail(self, key, actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self._detail(db, self._item(db, key, self._reviewer(db, actor)))

    def import_items(self, body, actor):
        if body.source_id and body.include_recent_cards:
            self.ingestion.source(body.source_id,actor,True)
        code, sql_scan = code_items(self.ecommerce, actor) if body.include_code_metrics else ([],{})
        cards, usage_summary = self._metabase_items(body.source_id, body.recent_days) if body.include_recent_cards else (
            [], {'scanned': 0, 'recent': 0, 'stale_excluded': 0, 'unknown_excluded': 0})
        new = 0; updated = 0
        with self.store.transaction() as db:
            scopes = []
            if body.include_code_metrics:scopes.append(('origin','code_metric'))
            if body.source_id and body.include_recent_cards:scopes.append(('source_id',body.source_id))
            for field, scope in scopes:
                db.execute(f'''INSERT OR IGNORE INTO kp_metric_intake_inactive SELECT id
                    FROM kp_metric_governance_items WHERE {field}=?
                    AND id NOT IN (SELECT item_id FROM kp_ontology_metric_handoffs)''',(scope,))
            # The document review owns this output. Reimporting the same card must
            # neither replace its reviewed SQL nor create a second copy of the measure.
            reviewed_outputs = {(r['source_object_id'], r['measure']) for r in db.execute('''
                SELECT DISTINCT g.source_object_id,json_extract(g.lineage,'$.measure') AS measure
                FROM kp_ontology_metric_handoffs h JOIN kp_metric_governance_items g ON g.id=h.item_id
                WHERE g.source_id=?''',(body.source_id,))}
            for item in code + cards:
                if item['origin']=='metabase_card' and (item['source_object_id'], item['lineage'].get('measure')) in reviewed_outputs:
                    continue
                action, row = self._upsert(item, db)
                db.execute('DELETE FROM kp_metric_intake_inactive WHERE id=?',(row['id'],))
                new += int(action == 'new')
                updated += int(action == 'updated')
            audit(db, actor['username'], 'metric_governance.imported', body.idempotency_key,
                  {'code_metrics':len(code),'recent_cards':usage_summary['recent'],'new_items':new,'updated_items':updated})
        counts = [r['state'] for r in self.list(actor)['items']]
        pending = counts.count('pending_review')
        modeling = counts.count('requires_modeling')
        coverage = usage_summary.get('coverage',{})
        return {'code_metrics':len(code),'code_sql_scan':sql_scan,'metabase_cards':usage_summary['recent'],
                'metabase_measures':sum(c['lineage']['classification']=='measure' for c in cards),
                'reports_to_identify':sum(c['lineage']['classification']=='report_needs_metric_review' for c in cards),
                'dashboards_scanned':coverage.get('dashboards',0),
                'membership_denied':len(coverage.get('membership_denied',[])),
                'metabase_cards_scanned': usage_summary['scanned'],
                'stale_usage_excluded': usage_summary['stale_excluded'],
                'unknown_usage_excluded': usage_summary['unknown_excluded'],
                'new_items': new,
                'updated_items': updated, 'pending_review': pending, 'requires_modeling': modeling,
                'recent_days': body.recent_days, 'state': 'pending_review'}

    def decide(self, key, body, actor):
        state = {
            'confirm_existing': 'confirmed',
            'new_candidate': 'new_candidate',
            'conflict': 'conflict',
            'requires_modeling': 'requires_modeling',
            'reject': 'rejected',
        }[body.decision]
        with self.store.transaction() as db:
            actor = self._reviewer(db, actor)
            self._item(db, key, actor)
            changed=db.execute("UPDATE kp_metric_governance_items SET state=?,reviewed_by=?,review_reason=?,updated=? WHERE id=? AND content_hash=? AND state='pending_review' AND id NOT IN (SELECT id FROM kp_metric_intake_inactive)",
                       (state, actor['username'], body.reason, time.time(), key, body.expected_hash)).rowcount
            if not changed:raise Problem('治理项已变更、已审核或不在本轮范围。',409)
            audit(db, actor['username'], 'metric_governance.decided', key,
                  {'decision': body.decision, 'reason': body.reason, 'content_hash': body.expected_hash})
            return self._detail(db, self._item(db, key, actor))

    def _check_publish_source(self, db, item):
        if not item['intake_active']:
            raise Problem('候选已不在本轮采集范围，请重新导入并核对。', 409)
        if item['origin'] == 'metabase_card':
            current = db.execute('''SELECT 1 FROM kp_ingestion_objects
                WHERE id=? AND source_id=? AND revision_id=? AND availability='current' ''',
                (item['source_object_id'], item['source_id'], item['source_revision'])).fetchone()
            if not current:
                raise Problem('原看板定义已变化或不可用，请重新导入并核对。', 409)
        elif item['origin'] == 'code_metric':
            self.check_code_evidence(item)

    def check_code_evidence(self, item):
        root = self.ecommerce.root.resolve()
        sql_root = Path(os.environ.get('ZHOSS_SQL_PROJECT', Path(__file__).resolve().parents[3]/'examples/demo/sql')).resolve()
        for ref in item['evidence']:
            if not ref.get('path') or not ref.get('sha256'):
                continue
            try:
                path = (root / ref['path']).resolve()
                if (path.is_relative_to(root) or path.is_relative_to(sql_root)) and path.is_file():
                    if hashlib.sha256(path.read_bytes()).hexdigest() == ref['sha256']:
                        continue
            except (OSError, RuntimeError):
                pass
            raise Problem('原代码定义已变化或不可用，请重新导入并核对。', 409)

    def change_publication(self, key, body, actor, action):
        # A hash-only client can only act on the initial cursor.
        versioned = isinstance(body, DirectoryActionRequest)
        expected = body.expected_version if versioned else 0
        reason = body.reason if versioned else LEGACY_PUBLISH_REASON
        with self.store.transaction() as db:
            actor = self._reviewer(db, actor, require_session=True)
            row = self._item(db, key, actor)
            if row['content_hash'] != body.expected_hash:
                raise Problem('候选来源已变更，请刷新并核对最新定义。', 409)
            # Global cursors can have gaps within an item's history.
            latest = db.execute('''SELECT version, action, snapshot, content_hash, published_by,
                COALESCE(request_hash,content_hash) AS request_hash, COALESCE(reason,?) AS reason
                ,COALESCE((SELECT MAX(p.version) FROM kp_metric_directory_releases p
                    WHERE p.item_id=r.item_id AND p.version<r.version),0) AS previous_version
                FROM kp_metric_directory_releases r WHERE item_id=? ORDER BY version DESC LIMIT 1''',
                (LEGACY_PUBLISH_REASON, key)).fetchone()
            version = latest['version'] if latest else 0
            # An exact retry can refer to the original base or to its still-current result.
            replay = (latest is not None and latest['action'] == action
                      and latest['request_hash'] == body.expected_hash and latest['reason'] == reason
                      and latest['published_by'] == actor['username']
                      and (expected == latest['previous_version'] or
                           (expected == version and (action == 'withdraw' or row['state'] == 'catalog_published'))))
            if expected != version and not replay:
                raise Problem(f'目录动作版本已变化，当前版本为 {version}，请刷新后重试。', 409)
            item = self._public(row)
            if action == 'publish':
                self._check_publish_source(db, item)
            if replay:
                return self._detail(db, row)

            if action == 'publish':
                restore = (row['state'] == 'catalog_withdrawn' and latest is not None
                           and latest['action'] == 'withdraw' and latest['content_hash'] == body.expected_hash)
                if row['state'] != 'new_candidate' and not restore:
                    raise Problem('仅已审核的新指标候选或同版已下架指标可以上架。', 409)
                snapshot = latest['snapshot'] if restore else encoded(self._directory_snapshot(item))
                release_hash = body.expected_hash
                state = 'catalog_published'
            else:
                if latest is None or latest['action'] != 'publish':
                    raise Problem('当前没有可下架的在线目录版本。', 409)
                # Withdraw exactly the published snapshot, even when a newer intake awaits review.
                snapshot = latest['snapshot']
                release_hash = latest['content_hash']
                state = 'catalog_withdrawn' if row['state'] == 'catalog_published' else row['state']

            now = time.time()
            cursor = db.execute('''INSERT INTO kp_metric_directory_releases
                (item_id,source_id,content_hash,snapshot,published_by,published_at,action,reason,request_hash)
                VALUES (?,?,?,?,?,?,?,?,?)''',
                (key, row['source_id'], release_hash, snapshot, actor['username'], now, action, reason, body.expected_hash))
            db.execute('UPDATE kp_metric_governance_items SET state=?,updated=? WHERE id=?', (state, now, key))
            audit(db, actor['username'], 'metric_governance.catalog_' + PUBLICATION_STATUS[action], key,
                  {'version': cursor.lastrowid, 'previous_version': version, 'content_hash': release_hash,
                   'expected_hash': body.expected_hash, 'reason': reason})
            return self._detail(db, self._item(db, key, actor))

    def publish(self, key, body, actor):
        return self.change_publication(key, body, actor, 'publish')

    def _directory_snapshot(self, item):
        lineage = item['lineage']
        formula = lineage.get('formula') or lineage.get('measure')
        anchors = [ref for ref in item['evidence'] if ref.get('sha256') and (ref.get('path') or ref.get('external_key'))]
        if not formula or not anchors or (item['origin'] == 'metabase_card' and lineage.get('classification') != 'measure'):
            raise Problem('这条记录尚未定位具体度量或来源证据，请先完善来源定义。', 409)
        card = next((ref for ref in anchors if ref.get('kind') == 'metabase_card_definition'), None)
        query = normalize_dataset_query(card['quote']) if card and isinstance(card.get('quote'), dict) else {}
        native = query.get('native') or {}
        sql = native.get('query') if isinstance(native, dict) else None
        definition = item['definition']
        if not definition or definition == 'Metabase 卡片查询定义，业务口径待审核。':
            definition = '沿用原 Metabase 卡片的已确认查询定义。'
        snapshot = {
            'id': item['id'], 'label': item['name'], 'definition': definition,
            'measure': formula, 'unit': lineage.get('unit') or '', 'grain': lineage.get('grain'),
            'tables': lineage.get('tables') or [], 'event_time': lineage.get('event_time'),
            'filters': lineage.get('filters') or [], 'source_sql': sql,
            'dashboards': [ref['dashboard_name'] for ref in (lineage.get('dashboard_refs') or []) if ref.get('dashboard_name')],
            'evidence': [{'path': ref.get('external_key') or ref.get('path'), 'locator': ref.get('locator') or '源文件',
                          'sha256': ref['sha256']} for ref in anchors],
            'content_hash': item['content_hash'], 'business_status': 'approved', 'can_trial': False,
            'directory_only': True, 'review_reason': item['review_reason'], 'origin': item['origin'],
        }
        if not sql:
            # Freeze only the selected evidence for structured queries and code definitions.
            snapshot['filter_analysis'] = self._filter_analysis(item, query)
        return snapshot

    def directory_items(self, actor, key=None):
        self.ecommerce.authorize(actor)
        rows = self.store.rows('''SELECT r.snapshot,r.source_id,r.content_hash,r.published_by,r.published_at,
                s.groups_json,g.content_hash AS intake_hash,
                CASE WHEN g.source_object_id IS NOT NULL AND (o.id IS NULL OR o.revision_id <> g.source_revision OR o.availability <> 'current')
                    THEN 1 ELSE 0 END AS source_changed
            FROM kp_metric_governance_items g
            JOIN kp_metric_directory_releases r ON r.version=(
                SELECT MAX(version) FROM kp_metric_directory_releases WHERE item_id=g.id)
            LEFT JOIN sources s ON s.id=r.source_id AND s.enabled=1
            LEFT JOIN kp_ingestion_objects o ON o.id=g.source_object_id
            WHERE r.action='publish' ''' + ('AND g.id=? ' if key is not None else '') +
            'ORDER BY r.version DESC', (key,) if key is not None else ())
        items = []
        for row in rows:
            if row['source_id'] is not None and not (row['groups_json'] and can_read(actor, row)):
                continue
            snapshot = json.loads(row['snapshot'])
            if 'filter_analysis' not in snapshot:
                snapshot['filter_analysis'] = extract_filter_analysis(
                    measure=snapshot.get('measure'), name=snapshot.get('label', '').rpartition(' · ')[2]
                    if ' · ' in snapshot.get('label', '') else None,
                    source_sql=snapshot.get('source_sql'), filters=snapshot.get('filters'))
            items.append(snapshot | {'published_by': row['published_by'], 'published_at': row['published_at'],
                         'source_changed': bool(row['source_changed'] or row['intake_hash'] != row['content_hash'])})
        return items

    def directory_graph(self, key, actor):
        items = self.directory_items(actor, key)
        if not items:
            raise Problem('指标不存在或无权访问。', 404)
        item = items[0]
        nodes = [{'id': key, 'label': item['label'], 'kind': 'metric', 'detail': item['definition']}]
        edges = []
        dependencies = [(table, 'table', '来源表', table) for table in item['tables']]
        dependencies += [(item['measure'], 'field', '度量表达式', item['measure']),
                         ('来源定义', 'document', '依据', item['evidence'])]
        for i, (label, kind, relation, detail) in enumerate(dependencies):
            node_id = f'{kind}:{i}'
            nodes.append({'id': node_id, 'label': label, 'kind': kind, 'detail': detail})
            edges.append({'id': f'{key}->{node_id}', 'source': key, 'target': node_id,
                          'label': relation, 'evidence': item['evidence']})
        return {'nodes': nodes, 'edges': edges, 'mode': '上架版本的来源依赖', 'content_hash': item['content_hash']}


def install_metric_governance(app, store, ecommerce, ingestion, user):
    service = MetricGovernance(store, ecommerce, ingestion)
    app.state.metric_governance = service
    root = '/api/semantic/v1/metric-governance'

    @app.get(root)
    def listing(request: Request, state: str | None = None, origin: str | None = None, compact: bool = False,
                include_catalog_history: bool = False):
        data = service.list(user(request, {'admin','reviewer'}), state, origin, include_catalog_history=include_catalog_history)
        if compact:
            for item in data['items']:
                item.pop('evidence',None)
                item['lineage']={k:item['lineage'].get(k) for k in (
                    'tables','dashboard_refs','classification','status','execution_scope',
                    'requires_dwd_dws_modeling','excluded_source',
                )}
        return data

    @app.get(root+'/{key}/sql/{index}')
    def sql_evidence(key:str,index:int,request:Request):
        item=service.detail(key,user(request,{'admin','reviewer'}))
        if not 0<=index<len(item['evidence']):raise Problem('来源证据不存在。',404)
        ref=item['evidence'][index]
        base=Path(os.environ.get('ZHOSS_SQL_PROJECT',Path(__file__).resolve().parents[3]/'examples/demo/sql')).resolve()
        if ref.get('kind')!='warehouse_sql' or not ref.get('sha256'):raise Problem('缺少 SQL 原件。',404)
        path=Path(ref['path']).resolve()
        if not path.is_relative_to(base) or path.suffix.lower()!='.sql' or not path.is_file():raise Problem('SQL 原件不可读。',409)
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=ref['sha256']:raise Problem('SQL 文件已更新，请重新导入。',409)
        return {'sql':raw.decode('utf-8'),'sha256':ref['sha256']}

    @app.get(root + '/summary')
    def summary(request: Request):
        actor = user(request, {'admin','reviewer'})
        rows = service.list(actor)['items']
        return {'total': len(rows), 'by_origin': {origin: sum(x['origin'] == origin for x in rows) for origin in sorted({x['origin'] for x in rows})},
                'by_state': {state: sum(x['state'] == state for x in rows) for state in sorted({x['state'] for x in rows})}}

    @app.get(root + '/{key}')
    def detail(key: str, request: Request):
        return service.detail(key, user(request, {'admin','reviewer'}))

    @app.post(root + '/import')
    def import_items(body: ImportRequest, request: Request):
        return service.import_items(body, user(request, {'admin', 'reviewer'}))

    @app.post(root + '/{key}/decision')
    def decision(key: str, body: DecisionRequest, request: Request):
        return service.decide(key, body, user(request, {'admin', 'reviewer'}))

    @app.post(root + '/{key}/publish')
    def publish(key: str, body: DirectoryActionRequest | PublishRequest, request: Request):
        return service.publish(key, body, user(request, {'admin', 'reviewer'}))

    @app.post(root + '/{key}/withdraw')
    def withdraw(key: str, body: DirectoryActionRequest, request: Request):
        return service.change_publication(key, body, user(request, {'admin', 'reviewer'}), 'withdraw')

    return service
