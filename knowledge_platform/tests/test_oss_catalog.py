"""Catalog reads use real local scans and never rely on the demo archive."""
import pytest

from kgsp.kb.catalog import Catalog
from kgsp.kb.db import Database
from kgsp.kb.service import Knowledge, Problem, checksum
from kgsp.kb.worker import execute


ADMIN = {'id': 'a', 'username': 'owner', 'role': 'admin', 'groups': ['team']}
READER = {'id': 'r', 'username': 'reader', 'role': 'reader', 'groups': ['team']}


@pytest.fixture
def documents(tmp_path):
    knowledge = Knowledge(Database(tmp_path / 'workspace'))
    path = tmp_path / 'Refund.md'
    path.write_text('首版退款口径', encoding='utf-8')
    source = knowledge.add_source('测试资料', 'file', str(path), ['team'], ADMIN['username'])
    execute(knowledge, knowledge.claim(source_id=source))
    catalog = Catalog(knowledge)
    doc, = catalog.list(ADMIN, status='pending')['items']
    return knowledge, catalog, path, doc


def publish(knowledge, catalog, key):
    proposal = catalog.detail(key, ADMIN)['proposal_id']
    change, _ = knowledge.proposal(proposal, ADMIN)
    knowledge.decide(proposal, change['payload_hash'], True, ADMIN)


def denied(status, method, *args):
    with pytest.raises(Problem) as error:
        method(*args)
    assert error.value.status == status


def test_pending_is_private_and_revisions_are_pinned(documents):
    knowledge, catalog, path, doc = documents
    key, first = doc['id'], doc['latest_revision']
    assert catalog.list(READER) == {'items': [], 'total': 0}
    denied(404, catalog.detail, key, READER)
    for read in (catalog.content, catalog.revision):
        denied(404, read, key, first, READER)

    publish(knowledge, catalog, key)
    assert catalog.list(READER, q='测试资料 refund', limit=0) == {'items': [], 'total': 1}
    assert catalog.list(READER, q='测试资料 无关')['total'] == 0
    path.write_text('新版退款口径', encoding='utf-8')
    knowledge.enqueue(doc['source_id'])
    execute(knowledge, knowledge.claim(source_id=doc['source_id']))
    second = catalog.detail(key, ADMIN)['selected_revision']
    assert second != first
    reader = catalog.detail(key, READER)
    assert reader['selected_revision'] == reader['latest_revision'] == first
    assert not reader['has_pending'] and not reader.get('proposal_id')
    assert [v['id'] for v in reader['revisions']] == [first]
    assert catalog.list(READER, status='pending')['total'] == 0
    for read in (catalog.content, catalog.revision):
        denied(404, read, key, second, READER)
    assert '首版' in catalog.content(key, first, READER)['blocks'][0]['text']
    assert '新版' in catalog.content(key, second, ADMIN)['blocks'][0]['text']

    publish(knowledge, catalog, key)
    detail = catalog.detail(key, READER)
    assert detail['selected_revision'] == second
    assert {v['id'] for v in detail['revisions'] if v['is_current']} == {second}
    for rev, expected in [(first, '首版退款口径'), (second, '新版退款口径')]:
        item, version = catalog.revision(key, rev, READER)
        assert item['name'] == path.name and version['content_hash'] == checksum(expected)
        body = catalog.content(key, rev, READER)
        assert body['characters'] == sum(len(b['text']) for b in body['blocks'])
        block = body['blocks'][0]
        assert block['id'] and block['locator'] and expected in block['text']


@pytest.mark.parametrize('reason', ['disabled', 'revoked', 'deleted'])
def test_existing_links_lose_access_even_for_admin(documents, reason):
    knowledge, catalog, _, doc = documents
    key, rev = doc['id'], doc['latest_revision']
    publish(knowledge, catalog, key)
    assert catalog.content(key, rev, ADMIN)['blocks']
    if reason == 'deleted':
        with knowledge.store.transaction() as db:
            db.execute('UPDATE objects SET deleted=1 WHERE id=?', (key,))
    else:
        groups = ['other'] if reason == 'revoked' else ['team']
        knowledge.change_source(doc['source_id'], reason != 'disabled', groups, ADMIN)
    for actor in (ADMIN, READER):
        assert catalog.list(actor) == {'items': [], 'total': 0}
        denied(404, catalog.detail, key, actor)
        for read in (catalog.content, catalog.revision):
            denied(404, read, key, rev, actor)


def test_wrong_document_changed_source_and_damaged_blob(documents):
    knowledge, catalog, path, doc = documents
    key, rev = doc['id'], doc['latest_revision']
    publish(knowledge, catalog, key)
    other = path.with_name('other.md')
    other.write_text('其他文档', encoding='utf-8')
    sid = knowledge.add_source('其他资料', 'file', str(other), ['team'], ADMIN['username'])
    execute(knowledge, knowledge.claim(source_id=sid))
    other_doc, = catalog.list(ADMIN, status='pending')['items']
    assert catalog.list(ADMIN, source_id=sid)['items'] == [other_doc]
    assert catalog.list(READER, source_id=sid)['total'] == 0
    for read in (catalog.content, catalog.revision):
        denied(404, read, other_doc['id'], rev, ADMIN)
        denied(404, read, key, other_doc['latest_revision'], ADMIN)

    raw = path.read_bytes()
    path.write_bytes(b'changed before scan')
    for read in (catalog.content, catalog.revision):
        denied(409, read, key, rev, READER)
    path.write_bytes(raw)
    (knowledge.store.blobs / checksum(raw)).write_bytes(b'damaged')
    for read in (catalog.content, catalog.revision):
        denied(409, read, key, rev, READER)


def test_evidence_cannot_be_substituted_after_approval(documents):
    knowledge, catalog, _, doc = documents
    key, rev = doc['id'], doc['latest_revision']
    publish(knowledge, catalog, key)
    with knowledge.store.transaction() as db:
        db.execute('UPDATE evidence SET text=? WHERE revision_id=?', ('未经审核', rev))
    denied(409, catalog.content, key, rev, READER)
