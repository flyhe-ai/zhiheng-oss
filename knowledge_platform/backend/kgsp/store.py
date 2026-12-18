from __future__ import annotations
import json
import time
from pathlib import Path
from .kb.db import Database
from .kb.service import Knowledge, audit, checksum, encoded, uid
from .kb.worker import execute

ROOT = Path(__file__).resolve().parents[3]
APP_ROOT = ROOT / 'knowledge_platform'

SCHEMA = '''
CREATE TABLE IF NOT EXISTS kp_metrics(id TEXT PRIMARY KEY, current_version TEXT, state TEXT NOT NULL DEFAULT 'active');
CREATE TABLE IF NOT EXISTS kp_versions(id TEXT PRIMARY KEY, metric_id TEXT NOT NULL, number INTEGER NOT NULL,
 definition TEXT NOT NULL, content_hash TEXT NOT NULL, evidence_refs TEXT NOT NULL, created REAL NOT NULL,
 actor TEXT NOT NULL, UNIQUE(metric_id,number));
CREATE TABLE IF NOT EXISTS kp_changes(id TEXT PRIMARY KEY, metric_id TEXT NOT NULL, base_version TEXT NOT NULL,
 payload TEXT NOT NULL, content_hash TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'draft', reason TEXT NOT NULL,
 validation TEXT, validation_hash TEXT, approved_hash TEXT, approved_by TEXT, actor TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS kp_runs(id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, kind TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'queued', request TEXT NOT NULL, result TEXT, error TEXT,
 evidence_refs TEXT NOT NULL, change_id TEXT, content_hash TEXT, created REAL NOT NULL, finished REAL,
 attempts INTEGER NOT NULL DEFAULT 0, lease_token TEXT, lease_until REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS kp_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ontology_candidate_batches(
 id TEXT PRIMARY KEY, document_hash TEXT NOT NULL, source_name TEXT NOT NULL, source_revision TEXT NOT NULL,
 document_json TEXT NOT NULL, created REAL NOT NULL, origin TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ontology_candidates(
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES ontology_candidate_batches(id), kind TEXT NOT NULL,
 semantic_id TEXT NOT NULL, payload_json TEXT NOT NULL, evidence_json TEXT NOT NULL, content_hash TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', approved_by TEXT, decision_reason TEXT, decision_note TEXT, decided REAL,
 UNIQUE(batch_id,kind,semantic_id));
CREATE TABLE IF NOT EXISTS kp_metric_governance_items(
 id TEXT PRIMARY KEY, stable_key TEXT UNIQUE NOT NULL, origin TEXT NOT NULL,
 metric_id TEXT, name TEXT NOT NULL, definition TEXT NOT NULL,
 source_id TEXT, source_object_id TEXT, source_revision TEXT,
 evidence TEXT NOT NULL, usage TEXT NOT NULL, lineage TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending_review', content_hash TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL, reviewed_by TEXT, review_reason TEXT);
CREATE TABLE IF NOT EXISTS kp_metric_intake_inactive(id TEXT PRIMARY KEY REFERENCES kp_metric_governance_items(id));
CREATE TABLE IF NOT EXISTS kp_ontology_metric_handoffs(
 candidate_id TEXT PRIMARY KEY REFERENCES ontology_candidates(id),
 item_id TEXT NOT NULL REFERENCES kp_metric_governance_items(id));
CREATE INDEX IF NOT EXISTS idx_kp_ontology_metric_handoffs_item ON kp_ontology_metric_handoffs(item_id);
CREATE INDEX IF NOT EXISTS idx_kp_metric_governance_state ON kp_metric_governance_items(state);
CREATE TABLE IF NOT EXISTS kp_metric_directory_releases(
 version INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES kp_metric_governance_items(id),
 source_id TEXT, content_hash TEXT NOT NULL, snapshot TEXT NOT NULL,
 published_by TEXT NOT NULL, published_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_kp_metric_directory_item ON kp_metric_directory_releases(item_id,version DESC);
'''

def initialize(home):
    store = Database(Path(home))
    with store.connect() as db:
        db.executescript(SCHEMA)
        # Keep historical release cursors, snapshots and attribution in place.
        db.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(kp_metric_directory_releases)')}
        for name, declaration in (
            ('action', "TEXT NOT NULL DEFAULT 'publish' CHECK(action IN ('publish','withdraw'))"),
            ('reason', 'TEXT'),
            ('request_hash', 'TEXT'),
        ):
            if name not in columns:
                db.execute(f'ALTER TABLE kp_metric_directory_releases ADD COLUMN {name} {declaration}')
    return store

def seed(store):
    if store.one("SELECT value FROM kp_settings WHERE key='seeded'"):
        return
    # Imported reference material is explicitly scoped to historical replay, not production approval.
    knowledge = Knowledge(store)
    actor = {'id':'reference-import', 'username':'演示参考导入', 'role':'admin', 'groups':['team']}
    paths = [
        ('资金流业务口径', 'examples/demo/funds.md'),
        ('电商三流业务词汇', 'examples/demo/terms.md'),
        ('合成数据与指标映射', 'semantic_platform/model.yaml'),
    ]
    refs = []
    for name, rel in paths:
        existing = store.one('SELECT id FROM sources WHERE root=?', (str(ROOT / rel),))
        source_id = existing['id'] if existing else knowledge.add_source(name, 'file', str(ROOT / rel), ['team'], actor['username'])
        while job := knowledge.claim():
            execute(knowledge, job)
        for p in knowledge.proposals(actor):
            row, src = knowledge.proposal(p['id'], actor)
            if src['id'] == source_id:
                knowledge.decide(p['id'], row['payload_hash'], True, actor)
        obj = store.one('SELECT * FROM objects WHERE source_id=? AND active_revision IS NOT NULL', (source_id,))
        if not obj:
            raise RuntimeError(f'无法登记历史参考资料：{name}')
        rev = store.one('SELECT * FROM revisions WHERE id=?', (obj['active_revision'],))
        ev = store.one('SELECT id FROM evidence WHERE revision_id=? ORDER BY rowid', (rev['id'],))
        refs.append({'object_id':obj['id'], 'revision_id':rev['id'], 'evidence_id':ev['id'],
                     'source_id':source_id, 'sha256':rev['content_hash'], 'name':name, 'path':rel})
    from semantic_platform.engine import load_archive
    model, _, _ = load_archive()
    with store.transaction() as db:
        for key, spec in model['metrics'].items():
            version = uid()
            definition = dict(spec) | {'id':key, 'owner':'待指定业务负责人', 'domain':'电商资金',
                'grain':model['grain'], 'timezone':model['timezone'], 'scope':'historical_replay',
                'dimensions':list(model['dimensions']), 'null_policy':'非法或空金额拒绝；不补零',
                'time_rule':'支付与退款分别按各自成功时间归日'}
            db.execute('INSERT OR IGNORE INTO kp_metrics VALUES (?,?,?)', (key,version,'active'))
            if not db.execute('SELECT id FROM kp_versions WHERE metric_id=?', (key,)).fetchone():
                raw = encoded(definition)
                db.execute('INSERT INTO kp_versions VALUES (?,?,?,?,?,?,?,?)',
                    (version,key,1,raw,checksum(raw),encoded(refs),time.time(),actor['username']))
        db.execute('INSERT OR REPLACE INTO kp_settings VALUES (?,?)', ('seeded',encoded(refs)))
        audit(db, actor['username'], 'historical_reference.imported', 'funds', {'production_approved':False})

def decode_version(row):
    return dict(row) | {'definition':json.loads(row['definition']), 'evidence_refs':json.loads(row['evidence_refs'])}

def now():
    return time.time()
