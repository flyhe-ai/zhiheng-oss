"""Permission-scoped document metadata, stored versions and original downloads."""
import json
import re

from .auth import can_read
from .connectors import current_hash
from .service import Problem, checksum, encoded


# Bind both pointers to the object. In particular a guessed revision id must
# never confer access to another document, even within the same source.
_DOCUMENTS = """
    SELECT s.*, o.id AS object_id, o.name AS object_name, o.type, o.source_key,
           o.latest_revision, a.id AS active_id, p.id AS pending_id
      FROM objects o JOIN sources s ON s.id=o.source_id
      LEFT JOIN revisions a ON a.id=o.active_revision AND a.object_id=o.id AND a.state='published'
      LEFT JOIN revisions p ON p.id=o.latest_revision AND p.object_id=o.id AND p.state='pending'
     WHERE s.enabled=1 AND o.deleted=0
"""


def _summary(row, actor):
    if not row or not can_read(actor, row):
        return None
    active = row['active_id']
    pending = row['pending_id'] if actor['role'] in {'admin', 'reviewer', 'agent'} else None
    if not (active or pending):
        return None
    # Project the latest *visible* revision. Readers must not learn about a
    # draft from either the pointer, the status filter or the result count.
    return {
        'id': row['object_id'], 'name': row['object_name'], 'type': row['type'],
        'source_id': row['id'], 'source_name': row['name'], 'deleted': False,
        'active_revision': active, 'latest_revision': pending or active,
        'has_current': bool(active), 'has_pending': bool(pending),
    }


def _document(db, key, actor):
    row = db.execute(_DOCUMENTS + ' AND o.id=?', (key,)).fetchone()
    item = _summary(row, actor)
    if not item:
        raise Problem('文档不存在或无权访问。', 404)
    return row, item


def _visible(version, item):
    return version['state'] == 'published' or (
        version['state'] == 'pending' and item['has_pending']
        and version['id'] == item['latest_revision']
    )


class Catalog:
    def __init__(self, knowledge):
        self.store = knowledge.store

    def list(self, actor, q='', status='all', limit=100, *, source_id=None):
        if status not in {'all', 'current', 'published', 'pending'}:
            raise Problem('不支持的文档状态。')
        terms = q.casefold().split()
        items, total = [], 0
        query, params = _DOCUMENTS, ()
        if source_id is not None:
            query += ' AND o.source_id=?'
            params = (source_id,)
        with self.store.connect() as db:
            for row in db.execute(query + ' ORDER BY o.updated DESC, o.rowid DESC', params):
                item = _summary(row, actor)
                if not item:
                    continue
                if status == 'pending' and not item['has_pending']:
                    continue
                if status in {'current', 'published'} and not item['has_current']:
                    continue
                title = (item['source_name'] + ' ' + item['name']).casefold()
                if not all(term in title for term in terms):
                    continue
                total += 1
                if len(items) < limit:
                    items.append(item)
        return {'items': items, 'total': total}

    def detail(self, key, actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            _, item = _document(db, key, actor)
            versions = db.execute("""SELECT id,state,created FROM revisions
                                     WHERE object_id=? ORDER BY created DESC,rowid DESC""", (key,))
            item['revisions'] = [
                dict(v, is_current=v['id'] == item['active_revision'], readable=True)
                for v in versions if _visible(v, item)
            ]
            item['selected_revision'] = item['latest_revision']
            if item['has_pending'] and actor['role'] in {'admin', 'reviewer'}:
                proposal = db.execute("""SELECT id FROM proposals WHERE object_id=? AND revision_id=?
                                         AND state='pending'""", (key, item['latest_revision'])).fetchone()
                if proposal:
                    item['proposal_id'] = proposal['id']
            return item

    def _revision(self, db, key, rev, actor):
        source, item = _document(db, key, actor)
        version = db.execute("""SELECT id,state,content_hash FROM revisions
                                WHERE object_id=? AND id=?""", (key, rev)).fetchone()
        if not version or not _visible(version, item):
            raise Problem('文档版本不存在或无权访问。', 404)
        record = db.execute(
            '''SELECT payload,payload_hash FROM proposals
               WHERE object_id=? AND revision_id=? AND state=?''',
            (key, rev, version['state'])).fetchone()
        if not record or checksum(record['payload']) != record['payload_hash']:
            raise Problem('文档审核记录缺失或已损坏。', 409)
        payload = json.loads(record['payload'])
        if (payload.get('object_id') != key or payload.get('revision_id') != rev
                or payload.get('content_hash') != version['content_hash']):
            raise Problem('原件与扫描记录不符。', 409)
        digest = version['content_hash']
        if not re.fullmatch('[0-9a-f]{64}', digest):
            raise Problem('原件摘要无效。', 409)
        blob = self.store.blobs / digest
        try:
            # A historical publication is pinned to its own immutable blob.
            # Only the latest scan should match the live upstream file.
            if rev == source['latest_revision'] and current_hash(source, source['source_key']) != digest:
                raise Problem('原文已改变，请重新扫描。', 409)
            if blob.is_symlink() or not blob.is_file() or checksum(blob.read_bytes()) != digest:
                raise Problem('文档原件缺失或校验失败。', 409)
        except (OSError, ValueError) as exc:
            raise Problem('原文不可读，请重新扫描。', 409) from exc
        return item, dict(version), payload.get('evidence_hash')

    def revision(self, key, rev, actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            item, version, _ = self._revision(db, key, rev, actor)
            return item, version

    def content(self, key, rev, actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            _, _, evidence_hash = self._revision(db, key, rev, actor)
            blocks = [dict(b) for b in db.execute(
                'SELECT id,locator,text FROM evidence WHERE revision_id=? ORDER BY rowid', (rev,))]
            evidence = [(b['locator'], b['text']) for b in blocks]
            if evidence_hash != checksum(encoded(evidence)):
                raise Problem('文档内容与扫描记录不符。', 409)
            return {'object_id': key, 'revision_id': rev, 'blocks': blocks,
                    'characters': sum(len(b['text']) for b in blocks)}
