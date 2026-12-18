"""Permission-aware drift inspection and bounded warehouse metadata receipts."""
from __future__ import annotations
import hashlib
import json
import time
from pathlib import Path

from .semantic_registry import digest, document_evidence
from .kb.service import Knowledge, Problem, audit, encoded, uid
from .kb.connectors import current_hash
from .warehouse import WarehouseError


class SemanticSources:
    TABLES = ('dws_ec.dws_trade_order_detail',
              'dwd_ec.dwd_trade_df_order_sku_detail',
              'dwd_ec.dwd_trade_df_refund_flow_record')

    def __init__(self, registry, warehouse):
        self.registry, self.warehouse, self.store = registry, warehouse, registry.store
        with self.store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_semantic_source_checks(
                id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,release_id TEXT NOT NULL,
                generation INTEGER NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS kp_semantic_warehouse_checks(
                id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,release_id TEXT NOT NULL,
                generation INTEGER NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL,
                idempotency_key TEXT,request_hash TEXT,UNIQUE(actor_id,idempotency_key))''')
            db.execute("UPDATE kp_semantic_warehouse_checks SET state='interrupted' WHERE state='running'")

    def _path(self, raw):
        path = Path(raw)
        return (path if path.is_absolute() else self.registry.ec.root / path).absolute()

    def _path_access(self, path, actor):
        """All registered policies apply, including overlapping directories."""
        permitted, available = True, True
        for source in self.store.rows('SELECT * FROM sources'):
            root = Path(source['root']).absolute()
            if path == root or source['kind'] in {'directory', 'git'} and path.is_relative_to(root):
                try:
                    Knowledge(self.store).source(source['id'], actor)
                    available = available and bool(source['enabled'])
                except Problem:
                    permitted = False
        return permitted, available

    def _snapshot(self, actor):
        # Only diagnostics skip content freshness. They still enforce the same
        # role, source and dependency permissions before revealing any records.
        self.registry.authorize(actor, True)
        status = self.registry.status(actor)
        if not status['active_release']:
            raise Problem('没有可检查的当前语义发布。', 409)
        row = self.registry._row(status['active_release'])
        payload = self.registry._payload(row)
        records = []
        for record in payload['records']:
            if any(not self._path_access(self._path(ref['path']), actor)[0]
                   for ref in document_evidence(record['evidence']) if ref.get('path')):
                continue
            try:
                if any(ref.get('source_type') in {'git_sql','catalog_entity'} for ref in record['evidence']):
                    self.registry.guard_governed_record(record, actor)
                for ref in document_evidence(record.get('document_refs', [])):
                    Knowledge(self.store).source(ref['source_id'], actor)
            except Problem:
                continue
            records.append(record)
        visible = {r['id'] for r in records}
        while True:
            reduced = [r for r in records if set(r.get('depends_on', [])) <= visible]
            if len(reduced) == len(records):
                break
            records, visible = reduced, {r['id'] for r in reduced}
        return row, payload, records, status

    def observe(self, actor):
        row, payload, records, status = self._snapshot(actor)
        results, path_states = [], {}
        for raw, expected in payload['source_manifest'].items():
            path = self._path(raw)
            permitted, available = self._path_access(path, actor)
            if not permitted:
                continue
            actual = None
            try:
                if not available:
                    state = 'unavailable'
                elif path.is_symlink() or path.stat().st_size > 20_000_000:
                    state = 'unreadable'
                else:
                    actual = hashlib.sha256(path.read_bytes()).hexdigest()
                    state = 'unchanged' if actual == expected else 'changed'
            except OSError:
                state = 'unreadable'
            path_states[str(path)] = state
            results.append({'path': str(path), 'expected_sha256': expected,
                            'actual_sha256': actual, 'state': state})
        changed_documents = set()
        for record in records:
            # _snapshot already rebound each visible Git observation against the fixed commit.
            for ref in record['evidence']:
                if ref.get('source_type') == 'git_sql':
                    results.append({'record_id': record['id'], 'source_type': 'git_sql',
                        'path': ref['path'], 'commit': ref['commit'], 'state': 'unchanged',
                        'expected_sha256': ref['file_sha256'], 'actual_sha256': ref['file_sha256']})
            for ref in document_evidence(record.get('document_refs', [])):
                source = Knowledge(self.store).source(ref['source_id'], actor)
                actual = None
                try:
                    obj = self.store.one('SELECT * FROM objects WHERE id=?', (ref['object_id'],))
                    rev = self.store.one('SELECT * FROM revisions WHERE id=?', (ref['revision_id'],))
                    if not source['enabled'] or not obj or obj['deleted']:
                        state = 'unavailable'
                    else:
                        actual = current_hash(source, obj['source_key'])
                        state = 'unchanged' if (actual == ref['sha256'] and obj['latest_revision'] == ref['revision_id']
                            and rev and rev['state'] in {'pending', 'published'}) else 'changed'
                except (OSError, ValueError, Problem):
                    state = 'unreadable'
                if state != 'unchanged':
                    changed_documents.add(record['id'])
                results.append({'source_id': source['id'], 'object_id': ref['object_id'],
                    'revision_id': ref['revision_id'], 'record_id': record['id'],
                    'expected_sha256': ref['sha256'], 'actual_sha256': actual, 'state': state})
        direct = set(changed_documents)
        for record in records:
            if any(path_states.get(str(self._path(ref['path'])), 'unreadable') != 'unchanged'
                   for ref in document_evidence(record['evidence']) if ref.get('path')):
                direct.add(record['id'])
        affected = set(direct)
        while True:
            more = {r['id'] for r in records if set(r.get('depends_on', [])) & affected}
            if more <= affected:
                break
            affected |= more
        impacted = [{'id': r['id'], 'name': r['name'], 'kind': r['kind'], 'maturity': r['maturity'],
                     'impact': 'direct_evidence' if r['id'] in direct else 'dependency'}
                    for r in records if r['id'] in affected]
        partial = not results or len(records) != len(payload['records']) or any(not self._path_access(self._path(raw), actor)[0]
                  for raw in payload['source_manifest'])
        state = 'changed' if any(s['state'] != 'unchanged' for s in results) else 'partial' if partial else 'unchanged'
        return {'release_id': row['id'], 'generation': status['generation'], 'state': state,
            'checked_at': time.time(), 'sources': results, 'affected_records': impacted,
            'consumer_policy': 'any_manifest_drift_blocks_release',
            'notice': '仅展示当前身份可读来源；失联不视为删除。本地发布文件摘要漂移阻断消费；文档撤权隐藏断言及依赖。核查不审批或切换版本。'}

    def checks(self, actor):
        self.registry.authorize(actor, True)
        result = self.observe(actor) | {'id': 'src_' + uid(), 'run_state': 'succeeded'}
        with self.store.transaction() as db:
            db.execute('INSERT INTO kp_semantic_source_checks VALUES (?,?,?,?,?,?,?)',
                (result['id'], actor['id'], result['release_id'], result['generation'],
                 result['run_state'], encoded(result), result['checked_at']))
            audit(db, actor['username'], 'semantic.sources_checked', result['id'], {'state': result['state']})
        return self.check_detail(result['id'], actor)

    def latest_checks(self, actor):
        self.registry.authorize(actor, True)
        return {'items': self.store.rows('SELECT id,state,created FROM kp_semantic_source_checks '
            'WHERE actor_id=? ORDER BY created DESC LIMIT 20', (actor['id'],))}

    def check_detail(self, key, actor):
        self.registry.authorize(actor, True)
        row = self.store.one('SELECT * FROM kp_semantic_source_checks WHERE id=? AND actor_id=?', (key, actor['id']))
        if not row:
            raise Problem('来源检查不存在或无权读取。', 404)
        current = self.observe(actor)
        if row['release_id'] != current['release_id'] or row['generation'] != current['generation']:
            raise Problem('来源检查版本已切换，请重新检查。', 409)
        # Old rich payload is never returned after an ACL/source change.
        return current | {'id': key, 'recorded_at': row['created'],
                          'recorded_state': json.loads(row['payload'])['state'], 'run_state': row['state']}

    def metrics(self, actor):
        self.registry.authorize(actor, True)
        row, payload, records, status = self.registry.active(actor)
        values = []
        for record in records:
            if record['id'] not in {'ec_gmv', 'ec_refund_amount', 'ec_valid_order_cnt'}:
                continue
            metric = record.get('metric') or {}
            excerpts = []
            sql_path = metric.get('source_sql')
            if sql_path:
                path = self._path(sql_path)
                if self._path_access(path, actor) == (True, True) and path.is_file() and not path.is_symlink():
                    raw = path.read_bytes()
                    sha = hashlib.sha256(raw).hexdigest()
                    terms = {metric.get('measure'), metric.get('event_time'), 'refund_time', 'new_order_no'} - {None}
                    for index, line in enumerate(raw.decode().splitlines(), 1):
                        if any(term in line for term in terms):
                            excerpts.append({'path': str(path), 'locator': 'line:' + str(index),
                                'line': index, 'sha256': sha, 'quote': line[:500]})
                        if len(excerpts) >= 8:
                            break
            values.append({'id': record['id'], 'name': record['name'], 'maturity': record['maturity'],
                'queryable': record['queryable'], 'definition': record['definition'],
                'mapping': metric, 'evidence': record['evidence'], 'sql_excerpts': excerpts,
                'limitations': metric.get('limitations', [])})
        from .semantic_retrieval import SemanticRetrieval
        used = [r for r in records if r['id'] in {v['id'] for v in values}]
        SemanticRetrieval(self.registry).guard(row['id'], status['generation'], used, actor)
        for value in values:
            value['sql_excerpts'] = [ref for ref in value['sql_excerpts']
                if self._path_access(self._path(ref['path']), actor) == (True, True)]
        return {'release_id': row['id'], 'generation': status['generation'], 'items': values,
                'notice': 'SQL引文是源码事实；字段存在不等于成功时间、渠道覆盖或口径已确认。'}

    def _metadata_guard(self, result, actor):
        row, _, _, status = self.registry.active(actor, result['release_id'])
        if status['generation'] != result['generation']:
            raise Problem('元数据核查的语义版本已切换。', 409)

    def warehouse_detail(self, key, actor):
        self.registry.authorize(actor, True)
        row = self.store.one('SELECT * FROM kp_semantic_warehouse_checks WHERE id=? AND actor_id=?', (key, actor['id']))
        if not row:
            raise Problem('元数据核查不存在或无权读取。', 404)
        result = json.loads(row['payload'])
        self._metadata_guard(result, actor)
        return result | {'state': row['state']}

    def warehouse_list(self, actor):
        self.registry.authorize(actor, True)
        return {'items': self.store.rows('SELECT id,state,created FROM kp_semantic_warehouse_checks '
            'WHERE actor_id=? ORDER BY created DESC LIMIT 20', (actor['id'],))}

    def warehouse_check(self, actor, tables=None, idempotency_key=None):
        self.registry.authorize(actor, True)
        row, payload, records, status = self.registry.active(actor)
        tables = sorted(set(self.TABLES if tables is None else tables))
        if not tables or any(t not in self.TABLES for t in tables):
            raise Problem('元数据核查表不在固定白名单。', 400)
        key = idempotency_key or uid()
        request_hash = digest({'tables': tables, 'release': row['id'], 'generation': status['generation']})
        with self.store.transaction() as db:
            previous = db.execute('SELECT id,request_hash FROM kp_semantic_warehouse_checks '
                'WHERE actor_id=? AND idempotency_key=?', (actor['id'], key)).fetchone()
            if previous:
                if previous['request_hash'] != request_hash:
                    raise Problem('元数据核查幂等键已用于其他范围或版本。', 409)
                return self.warehouse_detail(previous['id'], actor)
            if db.execute("SELECT id FROM kp_semantic_warehouse_checks WHERE state='running'").fetchone():
                raise Problem('已有数仓元数据核查正在运行。', 409)
            result = {'id': 'wh_' + uid(), 'release_id': row['id'], 'generation': status['generation'],
                'tables': tables, 'state': 'running', 'queries': 0, 'successful_queries': 0,
                'results': [], 'created': time.time(), 'scope': '固定表只读DESCRIBE；未读取业务行或写数仓'}
            db.execute('INSERT INTO kp_semantic_warehouse_checks VALUES (?,?,?,?,?,?,?,?,?)',
                (result['id'], actor['id'], row['id'], status['generation'], 'running',
                 encoded(result), result['created'], key, request_hash))
        result['state'] = 'succeeded'
        for table in tables:
            result['queries'] += 1
            try:
                fields = self.warehouse.describe(table)
                if not isinstance(fields, list) or not fields:
                    raise WarehouseError('empty_schema', '未读取到表字段。')
                result['successful_queries'] += 1
                result['results'].append({'table': table, 'state': 'succeeded', 'fields': fields,
                    'sha256': digest(fields), 'sql': 'DESCRIBE ' + table})
            except Exception as exc:
                result['state'] = 'failed'
                result['results'].append({'table': table, 'state': 'failed',
                    'error_code': exc.code if isinstance(exc, WarehouseError) else 'metadata_unavailable',
                    'error': '元数据核查未确认成功；未自动重试。'})
                if isinstance(exc, WarehouseError) and exc.state == 'outcome_unknown':
                    break
        result['finished'] = time.time()
        with self.store.transaction() as db:
            db.execute('UPDATE kp_semantic_warehouse_checks SET state=?,payload=? WHERE id=?',
                       (result['state'], encoded(result), result['id']))
            audit(db, actor['username'], 'semantic.warehouse_metadata_checked', result['id'],
                  {'state': result['state'], 'attempts': result['queries']})
        return self.warehouse_detail(result['id'], actor)
