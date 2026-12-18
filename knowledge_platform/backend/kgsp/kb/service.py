"""Local knowledge sources, immutable evidence, review and scan leases."""
from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def uid():
    return uuid4().hex


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def checksum(value):
    return hashlib.sha256(value.encode('utf-8') if isinstance(value, str) else value).hexdigest()


def audit(db, actor, action, target, details=None):
    db.execute('INSERT INTO audit(actor,action,target,detail,created) VALUES(?,?,?,?,?)',
               (actor, action, target, encoded({} if details is None else details), time.time()))


def _accessible(row, actor, enabled):
    from .auth import can_read
    if not row or (enabled and not row['enabled']) or (actor is not None and not can_read(actor, row)):
        raise Problem('来源不存在或无权访问。', 404)
    return dict(row)


class Knowledge:
    def __init__(self, store):
        self.store = store

    def source(self, key, actor=None, enabled=False):
        row = self.store.one('SELECT * FROM sources WHERE id=?', (key,))
        return _accessible(row, actor, enabled)

    def source_list(self, actor):
        from .auth import can_read
        result = []
        admin = actor['role'] == 'admin'
        for row in self.store.rows('SELECT * FROM sources ORDER BY rowid DESC'):
            if not can_read(actor, row) or (not admin and not row['enabled']):
                continue
            source = {k: row[k] for k in ('id', 'name', 'kind', 'enabled', 'last_scan')}
            if admin:
                source.update(root=row['root'], groups=json.loads(row['groups_json']),
                              last_error=row['last_error'])
            result.append(source)
        return result

    def add_source(self, name, kind, root, groups, actor):
        if not str(root).strip() or str(root).replace('\\', '/').startswith('//'):
            raise Problem('仅支持本地文件路径。')
        path = Path(root).expanduser().absolute()
        if kind not in {'file', 'directory', 'git'} or not name.strip():
            raise Problem('请提供来源名称和受支持的类型。')
        if path.is_symlink() or not (path.is_file() if kind == 'file' else path.is_dir()):
            raise Problem('本地来源路径无效。')
        key = uid()
        with self.store.transaction() as db:
            db.execute('INSERT INTO sources(id,name,kind,root,groups_json) VALUES(?,?,?,?,?)',
                       (key, name.strip(), kind, str(path), encoded(groups)))
            self._queue(db, key)
            audit(db, actor, 'source.added', key, {'kind': kind, 'groups': groups})
        return key

    def change_source(self, key, enabled, groups, actor):
        if actor['role'] != 'admin':
            raise Problem('仅管理员可更改来源策略。', 403)
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM sources WHERE id=?', (key,)).fetchone()
            _accessible(row, actor, False)
            db.execute('UPDATE sources SET enabled=?,groups_json=? WHERE id=?',
                       (int(enabled), encoded(groups), key))
            if not enabled:
                db.execute("""UPDATE jobs SET state='cancelled',lease_token=NULL,lease_until=0
                              WHERE source_id=? AND state IN ('queued','running')""", (key,))
            audit(db, actor['username'], 'source.policy', key, {'enabled': enabled, 'groups': groups})

    @staticmethod
    def _queue(db, key):
        queued = db.execute("SELECT id FROM jobs WHERE source_id=? AND state='queued'", (key,)).fetchone()
        if queued:
            return queued['id']
        job_id, now = uid(), time.time()
        db.execute("INSERT INTO jobs(id,source_id,state,due,created) VALUES(?,?,'queued',?,?)",
                   (job_id, key, now, now))
        return job_id

    def enqueue(self, key):
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM sources WHERE id=?', (key,)).fetchone()
            _accessible(row, None, True)
            return self._queue(db, key)

    def store_blob(self, item):
        digest = checksum(item.raw)
        if digest != item.checksum:
            raise Problem('原件摘要不匹配。', 409)
        path = self.store.blobs / digest
        if path.is_symlink():
            raise Problem('知识原件不能使用符号链接。', 409)
        if path.is_file():
            if checksum(path.read_bytes()) != digest:
                raise Problem('已存原件校验失败。', 409)
            return digest
        temp = self.store.blobs / ('.' + uid())
        try:
            temp.write_bytes(item.raw)
            temp.chmod(0o600)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        return digest

    def claim(self, source_id=None):
        with self.store.transaction() as db:
            now = time.time()
            db.execute("""UPDATE jobs SET state='failed',error='扫描租约多次过期',finished=?,
                          lease_token=NULL,lease_until=0 WHERE state='running'
                          AND lease_until<=? AND attempts>=3 AND (? IS NULL OR source_id=?)""",
                       (now, now, source_id, source_id))
            row = db.execute("""
                SELECT j.*,s.root,s.kind FROM jobs j JOIN sources s ON s.id=j.source_id
                WHERE s.enabled=1 AND (? IS NULL OR j.source_id=?)
                  AND ((j.state='queued' AND j.due<=?) OR (j.state='running' AND j.lease_until<=?))
                  AND NOT EXISTS (SELECT 1 FROM jobs busy WHERE busy.source_id=j.source_id
                                  AND busy.state='running' AND busy.lease_until>?)
                ORDER BY j.created,j.rowid LIMIT 1""", (source_id, source_id, now, now, now)).fetchone()
            if not row:
                return None
            job = dict(row, state='running', lease_token=uid(), lease_until=now+300,
                       attempts=row['attempts']+1)
            db.execute("""UPDATE jobs SET state='running',lease_token=:lease_token,
                          lease_until=:lease_until,attempts=:attempts WHERE id=:id""", job)
            return job

    def execute(self, job):
        from .connectors import snapshot
        from .parsers import parse
        source = self.source(job['source_id'], enabled=True)
        prepared = []
        for item in snapshot(source):
            self.store_blob(item)
            try:
                blocks = parse(item.key, item.raw)
            except ValueError:
                prepared.append((item, [], '文档解析失败，请检查文件内容和格式。'))
            else:
                prepared.append((item, blocks, None))
        self.apply_snapshot(job, prepared)

    def fail(self, job, exc):
        # Do not expose paths, file contents or raw connector errors via /api/jobs.
        error = str(exc) if isinstance(exc, Problem) else '扫描失败，请检查来源可用性和文件格式。'
        with self.store.transaction() as db:
            now = time.time()
            changed = db.execute("""UPDATE jobs SET state='failed',error=?,finished=?,lease_token=NULL,
                lease_until=0 WHERE id=? AND source_id=? AND state='running'
                AND lease_token=? AND lease_until>?""",
                (error, now, job['id'], job['source_id'], job['lease_token'], now))
            if changed.rowcount:
                db.execute('UPDATE sources SET last_error=? WHERE id=?', (error, job['source_id']))
                audit(db, 'worker', 'scan.failed', job['source_id'], {'job': job['id'], 'error': error})

    @staticmethod
    def _supersede(db, object_id):
        db.execute("UPDATE proposals SET state='superseded' WHERE object_id=? AND state='pending'",
                   (object_id,))
        db.execute("UPDATE revisions SET state='superseded' WHERE object_id=? AND state='pending'",
                   (object_id,))

    def apply_snapshot(self, job, prepared):
        with self.store.transaction() as db:
            now = time.time()
            valid = db.execute("""SELECT 1 FROM jobs j JOIN sources s ON s.id=j.source_id
                WHERE j.id=? AND j.source_id=? AND j.state='running' AND j.lease_token=?
                AND j.lease_until>? AND s.enabled=1 AND s.root=? AND s.kind=?""",
                (job['id'], job['source_id'], job['lease_token'], now, job['root'], job['kind'])).fetchone()
            if not valid:
                raise Problem('扫描租约已失效或来源已切换。', 409)
            source_id = job['source_id']
            previous = {r['source_key']: r for r in db.execute("""
                SELECT o.*,v.content_hash,v.state FROM objects o
                LEFT JOIN revisions v ON v.id=o.latest_revision WHERE o.source_id=?""", (source_id,))}
            seen = set()
            changed = errors = 0
            for item, blocks, error in prepared:
                if item.key in seen:
                    raise Problem('快照中存在重复文件。', 409)
                seen.add(item.key)
                obj = previous.pop(item.key, None)
                if error:
                    errors += 1
                if obj and not obj['deleted'] and obj['content_hash'] == item.checksum and (
                        (obj['state'] == 'failed') == bool(error)):
                    continue
                self._import(db, source_id, obj, item, blocks, error, now)
                changed += 1
            # Only a complete snapshot can withdraw absent objects. The managed
            # ingestion layer supplies explicit placeholders for missing files.
            for obj in previous.values():
                if not obj['deleted']:
                    self._supersede(db, obj['id'])
                    db.execute('UPDATE objects SET deleted=1,active_revision=NULL,updated=? WHERE id=?',
                               (now, obj['id']))
            message = f'{errors} 个文件解析失败。' if errors else None
            db.execute('UPDATE sources SET last_scan=?,last_error=? WHERE id=?', (now, message, source_id))
            finished = time.time()
            if not db.execute("""UPDATE jobs SET state=?,error=?,finished=?,lease_token=NULL,lease_until=0
                          WHERE id=? AND lease_until>?""", ('failed' if errors else 'succeeded',
                          message, finished, job['id'], finished)).rowcount:
                raise Problem('提交期间扫描租约过期。', 409)
            audit(db, 'worker', 'scan.completed', source_id,
                  {'job': job['id'], 'files': len(seen), 'changed': changed, 'errors': errors})

    def _import(self, db, source_id, obj, item, blocks, error, now):
        object_id = obj['id'] if obj else uid()
        base = obj['active_revision'] if obj else None
        revision = uid()
        if obj:
            self._supersede(db, object_id)
        else:
            path = Path(item.key)
            db.execute('INSERT INTO objects(id,source_id,source_key,name,type) VALUES(?,?,?,?,?)',
                       (object_id, source_id, item.key, path.name, path.suffix.lower().lstrip('.')))
        summary = error or ('文档内容更新' if base else '新增文档') + f'，共 {len(blocks)} 个内容块。'
        db.execute("""INSERT INTO revisions(id,object_id,content_hash,state,created,size,summary)
                      VALUES(?,?,?,?,?,?,?)""", (revision, object_id, item.checksum,
                      'failed' if error else 'pending', now, len(item.raw), summary))
        db.execute('UPDATE objects SET latest_revision=?,deleted=0,updated=? WHERE id=?',
                   (revision, now, object_id))
        if error:
            return
        db.executemany('INSERT INTO evidence(id,revision_id,locator,text) VALUES(?,?,?,?)',
                       ((uid(), revision, locator, text) for locator, text in blocks))
        old = '\n'.join(r['text'] for r in db.execute(
            'SELECT text FROM evidence WHERE revision_id=? ORDER BY rowid', (base,)))
        new = '\n'.join(text for _, text in blocks)
        diff = difflib.unified_diff(old.splitlines(), new.splitlines(), '现行版本', '待审版本', lineterm='')
        payload = encoded({'object_id': object_id, 'revision_id': revision, 'base_revision': base,
                           'content_hash': item.checksum, 'summary': summary, 'diff': '\n'.join(diff),
                           'evidence_hash': checksum(encoded(blocks))})
        db.execute("""INSERT INTO proposals(id,object_id,revision_id,payload,payload_hash,created)
                      VALUES(?,?,?,?,?,?)""", (uid(), object_id, revision, payload, checksum(payload), now))

    _pending = """SELECT p.*,o.source_id,o.name,o.source_key,o.active_revision,
                         r.content_hash,s.name AS source_name,s.groups_json
                  FROM proposals p JOIN objects o ON o.id=p.object_id
                  JOIN revisions r ON r.id=p.revision_id AND r.object_id=o.id
                  JOIN sources s ON s.id=o.source_id
                  WHERE p.state='pending' AND r.state='pending' AND o.latest_revision=r.id
                    AND o.deleted=0 AND s.enabled=1"""

    def proposals(self, actor):
        from .auth import can_read
        if actor['role'] not in {'admin', 'reviewer', 'agent'}:
            return []
        result = []
        with self.store.connect() as db:
            for row in db.execute(self._pending + ' ORDER BY p.created DESC,p.rowid DESC'):
                if can_read(actor, row):
                    result.append({k: row[k] for k in ('id', 'name', 'source_id', 'source_name',
                                   'object_id', 'revision_id', 'payload_hash', 'created', 'state')}
                                  | {'payload': json.loads(row['payload'])})
        return result

    def _proposal(self, db, key, actor):
        row = db.execute(self._pending + ' AND p.id=?', (key,)).fetchone()
        if not row or actor['role'] not in {'admin', 'reviewer', 'agent'}:
            raise Problem('待审更新不存在或无权访问。', 404)
        source = db.execute('SELECT * FROM sources WHERE id=?', (row['source_id'],)).fetchone()
        value = dict(row)
        value.pop('groups_json')
        return value, _accessible(source, actor, True)

    def proposal(self, key, actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self._proposal(db, key, actor)

    def decide(self, key, expected_hash, approve, actor):
        from .connectors import current_hash
        if actor['role'] not in {'admin', 'reviewer'}:
            raise Problem('仅管理员或审核人可处理文档更新。', 403)
        with self.store.transaction() as db:
            row, source = self._proposal(db, key, actor)
            if expected_hash != row['payload_hash'] or checksum(row['payload']) != expected_hash:
                raise Problem('审核内容已改变，请刷新。', 409)
            payload = json.loads(row['payload'])
            revision = row['revision_id']
            if approve:
                blocks = [(r['locator'], r['text']) for r in db.execute(
                    'SELECT locator,text FROM evidence WHERE revision_id=? ORDER BY rowid', (revision,))]
                if (payload['base_revision'] != row['active_revision'] or payload['revision_id'] != revision
                        or payload['object_id'] != row['object_id'] or payload['content_hash'] != row['content_hash']
                        or not blocks or checksum(encoded(blocks)) != payload['evidence_hash']):
                    raise Problem('文档基线或证据已变化。', 409)
                try:
                    digest = row['content_hash']
                    blob = self.store.blobs / digest
                    valid = (current_hash(source, row['source_key']) == digest and
                             not blob.is_symlink() and checksum(blob.read_bytes()) == digest)
                except (ValueError, OSError):
                    valid = False
                if not valid:
                    raise Problem('原文已变化或无法读取，请重新扫描。', 409)
                db.execute('UPDATE objects SET active_revision=?,updated=? WHERE id=?',
                           (revision, time.time(), row['object_id']))
            state = 'published' if approve else 'rejected'
            db.execute('UPDATE revisions SET state=? WHERE id=?', (state, revision))
            db.execute('UPDATE proposals SET state=?,decided=?,decided_by=? WHERE id=?',
                       (state, time.time(), actor['username'], key))
            audit(db, actor['username'], 'document.' + state, key,
                  {'revision_id': revision, 'source_id': source['id'], 'payload_hash': expected_hash})

    def evidence(self, key, actor, candidate=False):
        from .auth import can_read
        row = self.store.one("""SELECT e.*,r.content_hash,r.state,o.id AS object_id,o.source_id,
            o.source_key,o.latest_revision,o.active_revision,s.name AS source_name,s.groups_json
            FROM evidence e JOIN revisions r ON r.id=e.revision_id JOIN objects o ON o.id=r.object_id
            JOIN sources s ON s.id=o.source_id WHERE e.id=? AND s.enabled=1 AND o.deleted=0""", (key,))
        if not row or not can_read(actor, row):
            raise Problem('证据不存在或无权访问。', 404)
        pending = (candidate and actor['role'] in {'admin', 'reviewer', 'agent'}
                   and row['state'] == 'pending' and row['revision_id'] == row['latest_revision'])
        if not pending and row['state'] != 'published':
            raise Problem('证据不存在或无权访问。', 404)
        result = dict(row)
        result.pop('groups_json')
        if not candidate:
            result.pop('latest_revision')
            result.pop('source_key')
        return result
