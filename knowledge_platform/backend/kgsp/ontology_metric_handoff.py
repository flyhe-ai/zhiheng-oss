"""Route one reviewed document output to metric governance with its original SQL."""
import hashlib
import json
import re

from .candidate_tables import exact_document
from .metric_governance import digest
from .metric_topics import _one_member, _resolve, _settings
from .metric_topics_classify import family, NAMES
from .source_connectors import normalize_dataset_query, sql_lineage
from .kb.service import Problem, audit


CARD = 'card-9004.json'


def unavailable(reason):
    return {'status': 'unavailable', 'reason': reason}


def applies(db, candidate):
    if candidate['kind'] != 'doc_metric':
        return False
    evidence = json.loads(candidate['evidence_json'])
    obj = db.execute('SELECT name FROM objects WHERE id=? AND source_id=?',
                     (evidence['object_id'], evidence['source_id'])).fetchone()
    return bool(obj and obj['name'] == CARD)


def _bindings(db, candidate, tables):
    rows = [dict(r) | {'payload': json.loads(r['payload_json'])} for r in db.execute(
        'SELECT kind,semantic_id,payload_json,state,id FROM ontology_candidates WHERE batch_id=? ORDER BY rowid',
        (candidate['batch_id'],))]
    if sum(r['kind'] == 'doc_metric' for r in rows) != 1:
        return [], []
    metric = candidate['semantic_id']
    linked = {r['payload'].get('target_id') for r in rows if r['kind'] == 'doc_relation'
              and r['payload'].get('subject_id') == metric and r['state'] != 'rejected'}
    entities = []
    for row in rows:
        if row['kind'] != 'doc_entity' or row['semantic_id'] not in linked or row['state'] == 'rejected':
            continue
        entity = row['payload']
        for table in tables:
            if re.search(r'(?<![a-zA-Z0-9_$.])' + re.escape(table) + r'(?![a-zA-Z0-9_$.])',
                         entity.get('description', '').replace('`', ''), re.I):
                entities.append({'name': entity['name'], 'table': table})
    # Preserve independent candidate references even when extraction repeated a rule verbatim.
    rules = {}
    for row in rows:
        rule = row['payload']
        if row['kind'] == 'doc_rule' and rule.get('subject_id') == metric and row['state'] != 'rejected':
            key = (rule['name'], rule.get('description', ''), row['state'])
            entry = rules.setdefault(key, {'name': key[0], 'description': key[1], 'state': key[2], 'candidate_ids': []})
            entry['candidate_ids'].append(row['id'])
    return entities, list(rules.values())


def _linked(db, candidate):
    row = db.execute('''SELECT g.id,g.lineage FROM kp_ontology_metric_handoffs h
        JOIN kp_metric_governance_items g ON g.id=h.item_id WHERE h.candidate_id=?''',
        (candidate['id'],)).fetchone()
    if not row:
        return None
    proof = json.loads(row['lineage']).get('ontology_handoff')
    if not proof or proof.get('candidate_id') != candidate['id']:
        return unavailable('该来源已有新的审核版本，请打开当前候选。')
    member = _one_member(db, row['id'])
    return {'status': 'linked', 'topic_id': member['topic_id'], 'topic_name': member['topic_name'],
            'item_id': row['id'], 'proof': proof}


def prepare(db, candidate, document_ontology, actor, *, approving=False):
    """Return presentation and, only for a ready review, its server-built intake item."""
    from .ontology_metric_sql import analyze_order_union

    evidence = json.loads(candidate['evidence_json'])
    fresh, name = document_ontology.inspect_candidate(evidence, actor, approve=approving)
    if fresh != 'current' or name != CARD:
        return unavailable('指标候选的文档或基线已变化，请选择当前修订。'), None
    if candidate['state'] == 'rejected':
        return unavailable('指标候选已退回。'), None
    snapshot = db.execute('''SELECT v.content_hash,i.id AS ingestion_object,i.revision_id AS ingestion_revision
        FROM kp_document_ontology_runs run
        JOIN objects o ON o.id=run.object_id AND o.deleted=0
        JOIN revisions v ON v.id=run.revision_id AND v.id=o.latest_revision AND v.object_id=o.id
        JOIN kp_ingestion_configs cfg ON cfg.source_id=o.source_id AND cfg.provider='metabase'
        JOIN kp_ingestion_objects i ON i.source_id=o.source_id AND i.external_key=o.source_key
        JOIN kp_ingestion_object_versions iv ON iv.object_id=i.id AND iv.revision_id=i.revision_id
        WHERE run.id=? AND run.batch_id=? AND o.id=? AND o.source_id=? AND v.id=?
          AND i.external_key=? AND i.availability='current' AND iv.content_hash=v.content_hash''',
        (evidence['run_id'], candidate['batch_id'], evidence['object_id'], evidence['source_id'],
         evidence['revision_id'], CARD)).fetchone()
    if not snapshot:
        return unavailable('当前 Metabase 来源与候选文档的原件摘要不一致，请先核对来源版本。'), None
    linked = _linked(db, candidate)
    if linked:
        return linked, None
    if candidate['state'] != 'pending':
        return unavailable('该历史审核没有入治理回执。'), None
    if evidence.get('check', {}).get('status') in {'conflict', 'unknown'}:
        return unavailable('指标候选存在尚未解决的规则检查。'), None
    blocks = db.execute('SELECT locator,text FROM evidence WHERE revision_id=? ORDER BY rowid',
                        (evidence['revision_id'],))
    raw = exact_document(blocks, snapshot['content_hash'])
    try:
        card = json.loads(raw) if raw is not None else {}
    except (ValueError, RecursionError):
        card = {}
    if (not isinstance(card, dict) or card.get('kind') != 'card' or str(card.get('external_id')) != '3710'
            or not isinstance(card.get('dataset_query'), dict)):
        return unavailable('无法按文档摘要还原 card-9004 的原始查询。'), None
    dataset = card['dataset_query']
    native = normalize_dataset_query(dataset).get('native')
    sql = native.get('query') if isinstance(native, dict) else None
    if not isinstance(sql, str) or not sql.strip():
        return unavailable('当前报表缺少原始 SQL。'), None
    tables = sql_lineage(sql).get('qualified_tables', [])
    entities, rules = _bindings(db, candidate, tables)
    analysis = analyze_order_union(sql, entities)
    if (not analysis or not all(b.get('entity') for b in analysis['branches'])
            or family(analysis['measure']) != 'valid_orders'):
        return unavailable('无法从本版 SQL 唯一核对有效单量输出、分支去重和关联实体。'), None
    topic_id, topic_name = _resolve('valid_orders', NAMES['valid_orders'], _settings(db))
    payload = json.loads(candidate['payload_json'])
    proof = {**analysis, 'sql': sql, 'sql_sha256': hashlib.sha256(sql.encode()).hexdigest(),
             'revision_id': evidence['revision_id'], 'document_sha256': snapshot['content_hash'],
             'candidate_id': candidate['id'], 'rules': rules}
    item = {
        'id': '3710:ontology:' + digest(analysis['measure']), 'origin': 'metabase_card',
        'name': card.get('name') or payload['name'], 'definition': payload.get('description') or payload['name'],
        'metric_id': None, 'source_id': evidence['source_id'], 'source_object_id': snapshot['ingestion_object'],
        'source_revision': snapshot['ingestion_revision'], 'usage': card.get('usage') or {},
        'evidence': [{'kind': 'metabase_card_definition', 'source_id': evidence['source_id'],
                      'object_id': snapshot['ingestion_object'], 'revision_id': snapshot['ingestion_revision'],
                      'external_key': CARD, 'locator': 'dataset_query', 'sha256': snapshot['content_hash'], 'quote': dataset}],
        'lineage': {'classification': 'measure', 'measure': analysis['measure'], 'formula': analysis['formula'],
                    'tables': [b['table'] for b in analysis['branches']], 'card_name': card.get('name'),
                    'execution_scope': 'governance_only', 'dashboard_refs': card.get('dashboard_refs') or [],
                    'ontology_handoff': proof},
    }
    return {'status': 'ready', 'topic_id': topic_id, 'topic_name': topic_name, 'proof': proof}, item


def transfer(db, candidate, item, governance, actor):
    # Reuse an independently imported identical named output within this source.
    # Preserve its item id, topic moves, history, and published versions.
    prior = db.execute('''SELECT id,stable_key FROM kp_metric_governance_items
        WHERE source_id=? AND source_object_id=? AND json_extract(lineage,'$.measure')=?
        AND origin='metabase_card' ''', (item['source_id'], item['source_object_id'],
                                         item['lineage']['measure'])).fetchall()
    if len(prior) > 1:
        raise Problem('该来源存在多条相同输出的治理项，请核对后重试。', 409)
    key = f"metabase:{item['source_id']}:{item['id']}"
    if prior and prior[0]['stable_key'] != key:
        db.execute('UPDATE kp_metric_governance_items SET stable_key=? WHERE id=?', (key, prior[0]['id']))
    _, row = governance._upsert(item, db)
    db.execute('DELETE FROM kp_metric_intake_inactive WHERE id=?', (row['id'],))
    governance._item(db, row['id'], actor)
    member = _one_member(db, row['id'])
    expected = _resolve('valid_orders', NAMES['valid_orders'], _settings(db))[0]
    if member['topic_id'] != expected:
        raise Problem('该来源已有不同主题的治理决定，请先核对归属。', 409)
    db.execute('INSERT INTO kp_ontology_metric_handoffs(candidate_id,item_id) VALUES (?,?)',
               (candidate['id'], row['id']))
    audit(db, actor['username'], 'ontology_candidate.metric_handoff', candidate['id'],
          {'item_id': row['id'], 'topic_id': expected, 'sql_sha256': item['lineage']['ontology_handoff']['sql_sha256']})
    return _linked(db, candidate)
