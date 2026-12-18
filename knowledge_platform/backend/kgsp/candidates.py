"""Persistent imported suggestions; approval never writes canonical definitions."""
import hashlib
import json
import time
from .kb.service import Problem, audit
from knowledge_platform.integrations.auto_ontology.adapter import encoded,validate,UPSTREAM_COMMIT
from .candidate_compare import compare_gmv
from .candidate_overview import entity_overview
from .candidate_tables import card_table_evidence
from . import ontology_metric_handoff as handoff


def sha(value):return hashlib.sha256(value.encode()).hexdigest()


class Candidates:
    def __init__(self,store):self.store=store;self.document_ontology=None;self.metric_governance=None

    @staticmethod
    def _read(row):
        value=dict(row)
        value['payload']=json.loads(value.pop('payload_json'))
        value['evidence']=json.loads(value.pop('evidence_json'))
        return dict(value, executable=False, published=False)

    def list(self,actor=None):
        items=[]
        document_info={}
        for row in self.store.rows('SELECT * FROM ontology_candidates ORDER BY rowid DESC LIMIT 5000'):
            value=self._read(row)
            if value['kind'].startswith('doc_'):
                if not actor or not self.document_ontology:continue
                try:
                    evidence=value['evidence']
                    key=(value['batch_id'],evidence.get('run_id'),evidence.get('source_id'),evidence.get('object_id'))
                    if key not in document_info:
                        document_info[key]=self.document_ontology.inspect_candidate(evidence,actor)
                    value['evidence_status'],value['source_document_name']=document_info[key]
                except Problem:continue
            items.append(value)
        return {'items':items,'model_status':'not_configured','generation_verified':False,'upstream_commit':UPSTREAM_COMMIT}

    def source_tables(self,key,actor):
        row=self.store.one("SELECT * FROM ontology_candidates WHERE id=? AND kind IN ('doc_entity','doc_metric')",(key,))
        if not row or not self.document_ontology:
            raise Problem('文档候选不存在或无权查看。',404)
        evidence=self._read(row)['evidence']
        freshness,name=self.document_ontology.inspect_candidate(evidence,actor)
        revision=self.store.one('''SELECT v.id,v.content_hash
            FROM kp_document_ontology_runs r JOIN revisions v ON v.id=r.revision_id AND v.object_id=r.object_id
            WHERE r.id=? AND r.batch_id=? AND r.object_id=? AND v.id=?''',
            (evidence.get('run_id'),row['batch_id'],evidence.get('object_id'),evidence.get('revision_id')))
        if not revision or not name:
            return card_table_evidence(None,[],None) | {'evidence_status':freshness}
        blocks=self.store.rows('SELECT locator,text FROM evidence WHERE revision_id=? ORDER BY rowid',(revision['id'],))
        return card_table_evidence(name,blocks,revision['content_hash']) | {
            'revision_id':revision['id'], 'evidence_status':freshness}

    def overview(self,key,actor):
        row=self.store.one("SELECT * FROM ontology_candidates WHERE id=? AND kind IN ('term','doc_entity')",(key,))
        if not row:
            raise Problem('实体候选不存在。',404)
        entity=self._read(row)
        batch=self.store.one('SELECT document_json FROM ontology_candidate_batches WHERE id=?',(row['batch_id'],))
        if not batch:
            raise Problem('候选来源批次不存在。',404)
        document=None
        if row['kind']=='doc_entity':
            if not self.document_ontology:
                raise Problem('文档候选治理未初始化。',503)
            entity['evidence_status']=self.document_ontology.guard_candidate(entity['evidence'],actor)
        else:
            document=json.loads(batch['document_json'])
        records=[self._read(item) for item in self.store.rows(
            'SELECT * FROM ontology_candidates WHERE batch_id=? ORDER BY rowid',(row['batch_id'],))]
        return entity_overview(entity,records,document)

    def comparison(self,key,baseline):
        row=self.store.one('SELECT * FROM ontology_candidates WHERE id=?',(key,))
        if not row:raise Problem('候选不存在。',404)
        payload=json.loads(row['payload_json'])
        if row['kind']!='sql_attribute' or payload.get('name','').strip().casefold() not in {'gmv','电商gmv'}:
            raise Problem('当前仅支持 GMV SQL 属性候选的口径比对。',422)
        candidate=dict(row)|{'payload':payload,'evidence':json.loads(row['evidence_json'])}
        return compare_gmv(candidate,baseline)

    def import_document(self,body,actor):
        try:raw,items=validate(body.document)
        except (ValueError,TypeError,KeyError,RecursionError):raise Problem('模型结构、标识或引用不符合 Auto Ontology 交换契约。',422) from None
        document_hash=sha(raw)
        # Bind imports to source identity and revision, not just model text.
        batch_id='aob_'+sha(encoded([document_hash,body.source_name,body.source_revision]))
        with self.store.transaction() as db:
            existing=db.execute('SELECT id FROM ontology_candidate_batches WHERE id=?',(batch_id,)).fetchone()
            if not existing:
                db.execute('INSERT INTO ontology_candidate_batches VALUES (?,?,?,?,?,?,?)',
                    (batch_id,document_hash,body.source_name,body.source_revision,raw,time.time(),'auto_ontology_interchange'))
                for kind,key,payload,locator in items:
                    evidence={'source_name':body.source_name,'source_revision':body.source_revision,'sha256':document_hash,'locator':locator,
                        'scope':'import_document_not_business_validation'}
                    content_hash=sha(encoded({'payload':payload,'evidence':evidence}))
                    candidate_id='aoc_'+sha(encoded([batch_id,kind,key]))
                    db.execute('INSERT INTO ontology_candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                        (candidate_id,batch_id,kind,key,encoded(payload),encoded(evidence),content_hash,'pending',None,None,None,None))
                audit(db,actor['username'],'ontology_candidate.imported',batch_id,{'document_hash':document_hash,'count':len(items)})
        return {'id':batch_id,'document_hash':document_hash,'origin':'auto_ontology_interchange','generation_verified':False,
                'count':len(items),'idempotent':bool(existing)}

    def metric_handoff(self,key,actor):
        with self.store.connect() as db:
            db.execute('BEGIN')
            row=db.execute("SELECT * FROM ontology_candidates WHERE id=? AND kind='doc_metric'",(key,)).fetchone()
            if not row or not self.document_ontology:
                raise Problem('文档指标候选不存在。',404)
            if not handoff.applies(db,row):
                self.document_ontology.guard_candidate(json.loads(row['evidence_json']),actor)
                return handoff.unavailable('此来源尚未接入候选审核转指标治理。')
            preview,_=handoff.prepare(db,row,self.document_ontology,actor)
            return preview

    def decide(self,key,body,actor):
        with self.store.transaction() as db:
            row=db.execute('SELECT * FROM ontology_candidates WHERE id=?',(key,)).fetchone()
            if not row:raise Problem('候选不存在。',404)
            transfer_metric=body.approve and handoff.applies(db,row)
            if row['kind'].startswith('doc_'):
                if not self.document_ontology:raise Problem('文档候选治理未初始化。',503)
                if not transfer_metric:
                    self.document_ontology.guard_candidate(json.loads(row['evidence_json']),actor,approve=body.approve)
            receipt=None
            if transfer_metric:
                current=self.metric_governance._reviewer(db,actor)
                preview,item=handoff.prepare(db,row,self.document_ontology,current,approving=True)
            if row['content_hash']!=body.expected_hash:
                raise Problem('候选已变化或已处理。',409)
            if transfer_metric:
                if (preview['status']=='linked' and row['state']=='approved' and row['approved_by']==current['username']
                        and row['decision_reason']==body.reason and row['decision_note']==body.evidence_note):
                    return {'id':key,'state':'approved','published':False,'approved_by':row['approved_by'],'metric_handoff':preview}
                if preview['status']!='ready':
                    raise Problem(preview.get('reason','候选已有不同的审核决定。'),409)
                receipt=handoff.transfer(db,row,item,self.metric_governance,current)
            if row['state']!='pending':raise Problem('候选已变化或已处理。',409)
            state='approved' if body.approve else 'rejected'
            changed=db.execute("UPDATE ontology_candidates SET state=?,approved_by=?,decision_reason=?,decision_note=?,decided=? WHERE id=? AND state='pending' AND content_hash=?",
                (state,actor['username'],body.reason,body.evidence_note,time.time(),key,body.expected_hash))
            if changed.rowcount!=1:raise Problem('候选已被其他审核处理。',409)
            audit(db,actor['username'],'ontology_candidate.decided',key,{'state':state,'published':False,'content_hash':row['content_hash']})
        result={'id':key,'state':state,'published':False,'approved_by':actor['username']}
        if receipt:result['metric_handoff']=receipt
        return result
