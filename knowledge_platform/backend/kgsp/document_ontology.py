"""Versioned document evidence → governed ontology candidates, never executable facts."""
import hashlib
import json
import threading
import time

from .kb.auth import principal
from .kb.connectors import current_hash
from .kb.service import Knowledge, Problem, audit, checksum, encoded, uid
from .document_extraction import validate_extraction

CONTRACT = 'document-ontology-v1'


class DocumentOntology:
    def __init__(self, store, ecommerce, models):
        self.store, self.ec, self.models = store, ecommerce, models
        self.knowledge = Knowledge(store)
        self.stop=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True)
        with store.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS kp_document_ontology_sources(
                    source_id TEXT PRIMARY KEY REFERENCES sources(id), actor_id TEXT NOT NULL REFERENCES users(id));
                CREATE TABLE IF NOT EXISTS kp_document_ontology_runs(
                    id TEXT PRIMARY KEY, object_id TEXT NOT NULL, revision_id TEXT NOT NULL UNIQUE,
                    actor_id TEXT NOT NULL, state TEXT NOT NULL, context_json TEXT NOT NULL,
                    result_json TEXT, batch_id TEXT, error TEXT, created REAL NOT NULL, finished REAL,
                    attempt_token TEXT NOT NULL DEFAULT '');
            ''')
            db.execute("UPDATE kp_document_ontology_runs SET state='failed', error='服务在模型调用中断开；请核查远端结果后显式重试。', finished=? WHERE state='running'",(time.time(),))

    def authorize(self, actor, write=False):
        self.ec.authorize(actor)
        if actor['role'] not in ({'admin', 'reviewer'} if write else {'admin', 'reviewer', 'agent'}):
            raise Problem('当前身份无权管理文档本体候选。', 403)

    def watch(self, source_id, actor):
        self.authorize(actor, True)
        self.knowledge.source(source_id, actor, enabled=True)
        with self.store.transaction() as db:
            db.execute('INSERT INTO kp_document_ontology_sources VALUES (?,?) ON CONFLICT(source_id) DO UPDATE SET actor_id=excluded.actor_id',
                       (source_id, actor['id']))
            audit(db, actor['username'], 'document_ontology.watch', source_id)

    def snapshot(self, object_id, revision_id, actor):
        self.authorize(actor)
        obj = self.store.one('SELECT * FROM objects WHERE id=?', (object_id,))
        if not obj:
            raise Problem('文档不存在或无权访问。', 404)
        source = self.knowledge.source(obj['source_id'], actor, enabled=True)
        revision = self.store.one('SELECT * FROM revisions WHERE id=? AND object_id=?', (revision_id, object_id))
        if obj['deleted'] or obj['latest_revision'] != revision_id or not revision or revision['state'] not in {'pending','published'}:
            raise Problem('只能解析最新且未退回的文档版本，请重新扫描或选择最新版本。', 409)
        try:
            matches = current_hash(source, obj['source_key']) == revision['content_hash']
        except (OSError, ValueError):
            matches = False
        if not matches:
            raise Problem('原文已改变或不可读，请重新扫描后解析。', 409)
        blocks = self.store.rows('SELECT * FROM evidence WHERE revision_id=? ORDER BY rowid', (revision_id,))
        if not blocks or len(blocks)>200 or sum(len(b['text']) for b in blocks)>120000:
            raise Problem('本体提取限200块/120000字符，空文档或超限文档请先拆分；未截断。', 413)
        evidence = [{'evidence_id':b['id'], 'quote':b['text'], 'locator':b['locator'],
                     'revision_id':revision_id, 'object_id':object_id, 'source_id':source['id'],
                     'source_name':source['name'], 'source_revision':revision_id,
                     'sha256':revision['content_hash'], 'block_sha256':checksum(b['text'])} for b in blocks]
        metric = next(m for m in self.ec.catalog(actor)['items'] if m['id']=='ec_gmv')
        return {'contract':CONTRACT, 'object_id':object_id, 'revision_id':revision_id,
                'source_id':source['id'], 'source_name':source['name'], 'evidence':evidence,
                'baseline':metric}

    def enqueue(self, object_id, revision_id, actor):
        self.authorize(actor, True)
        context = self.snapshot(object_id, revision_id, actor)
        self.watch(context['source_id'], actor)
        state = 'queued' if self.models.status()['configured'] else 'awaiting_model'
        with self.store.transaction() as db:
            row = db.execute('SELECT id FROM kp_document_ontology_runs WHERE revision_id=?', (revision_id,)).fetchone()
            key = row['id'] if row else 'doconto_'+uid()
            if not row:
                db.execute('INSERT INTO kp_document_ontology_runs VALUES (?,?,?,?,?,?,NULL,NULL,NULL,?,NULL,\'\')',
                           (key,object_id,revision_id,actor['id'],state,encoded(context),time.time()))
                audit(db,actor['username'],'document_ontology.queued',key,{'revision_id':revision_id})
        return self.get(key, actor)

    def get(self, key, actor):
        self.authorize(actor)
        row = self.store.one('SELECT * FROM kp_document_ontology_runs WHERE id=?', (key,))
        if not row:
            raise Problem('文档本体任务不存在。',404)
        context = json.loads(row['context_json'])
        self.knowledge.source(context['source_id'], actor, enabled=True)
        obj = self.store.one('SELECT deleted FROM objects WHERE id=?', (row['object_id'],))
        if not obj or obj['deleted']:
            raise Problem('文档不存在或无权访问。', 404)
        return {k:v for k,v in row.items() if k not in {'context_json','result_json'}} | {
            'evidence':context['evidence'], 'baseline':context['baseline'],
            'result':json.loads(row['result_json']) if row['result_json'] else None,
            'published':False, 'executable':False}

    def list(self, object_id, actor):
        self.authorize(actor)
        obj=self.store.one('SELECT * FROM objects WHERE id=?',(object_id,))
        if not obj:raise Problem('文档不存在。',404)
        self.knowledge.source(obj['source_id'],actor,enabled=True)
        rows=self.store.rows('SELECT id FROM kp_document_ontology_runs WHERE object_id=? ORDER BY created DESC LIMIT 30',(object_id,))
        return {'runs':[self.get(r['id'],actor) for r in rows],
                'auto_enabled':bool(self.store.one('SELECT source_id FROM kp_document_ontology_sources WHERE source_id=?',(obj['source_id'],)))}

    def current(self, context, actor):
        now=self.snapshot(context['object_id'],context['revision_id'],actor)
        if (now['baseline']['content_hash']!=context['baseline']['content_hash'] or
                now['evidence']!=context['evidence']):
            raise Problem('文档证据或指标基线已变化，请重新扫描并准备任务。',409)

    def sync(self):
        for watch in self.store.rows('SELECT * FROM kp_document_ontology_sources'):
            user=self.store.one('SELECT * FROM users WHERE id=?',(watch['actor_id'],))
            if not user:continue
            actor=principal(user)
            for obj in self.store.rows('SELECT * FROM objects WHERE source_id=? AND deleted=0',(watch['source_id'],)):
                if not obj['latest_revision'] or self.store.one('SELECT id FROM kp_document_ontology_runs WHERE revision_id=?',(obj['latest_revision'],)):continue
                try:self.enqueue(obj['id'],obj['latest_revision'],actor)
                except Problem as exc:
                    if exc.status != 413:continue
                    # Persist size/empty-document rejection so automatic intake is observable.
                    context={'source_id':obj['source_id'],'evidence':[],'baseline':None}
                    with self.store.transaction() as db:
                        db.execute("INSERT OR IGNORE INTO kp_document_ontology_runs VALUES (?,?,?,?,?,?,NULL,NULL,?,?,?, '')",
                                   ('doconto_'+uid(),obj['id'],obj['latest_revision'],actor['id'],'failed',encoded(context),str(exc),time.time(),time.time()))

    def step(self):
        self.sync()
        if not self.models.status()['configured']:return False
        with self.store.transaction() as db:
            row=db.execute("SELECT * FROM kp_document_ontology_runs WHERE state IN ('queued','awaiting_model') ORDER BY CASE state WHEN 'queued' THEN 0 ELSE 1 END, created LIMIT 1").fetchone()
            if not row:return False
            row=dict(row);token=uid()
            db.execute("UPDATE kp_document_ontology_runs SET state='running',attempt_token=? WHERE id=?",(token,row['id']))
        context=json.loads(row['context_json'])
        user=self.store.one('SELECT * FROM users WHERE id=?',(row['actor_id'],))
        receipt=None
        try:
            if not user:raise Problem('任务发起身份已失效。',409)
            actor=principal(user);self.authorize(actor,True);self.current(context,actor)
            raw,receipt=self.models.extract_document(context)
            items,uncertainties=validate_extraction(raw,context)
            # Recheck after the external call; a newer scan/withdrawal must win.
            with self.store.transaction() as db:
                user=db.execute('SELECT * FROM users WHERE id=?',(row['actor_id'],)).fetchone()
                if not user:raise Problem('任务发起身份已失效。',409)
                actor=principal(user);self.authorize(actor,True)
                self.current(context,actor)
                lock=db.execute('SELECT state,attempt_token FROM kp_document_ontology_runs WHERE id=?',(row['id'],)).fetchone()
                if lock['state']!='running' or lock['attempt_token']!=token:raise Problem('本次调用结果已迟到，拒绝登记。',409)
                document_hash=checksum(encoded(raw))
                batch_id='docbatch_'+checksum(encoded([row['id'],document_hash]))
                previous=db.execute('SELECT id,batch_id FROM kp_document_ontology_runs WHERE object_id=? AND revision_id<>? AND batch_id IS NOT NULL ORDER BY created DESC LIMIT 10',
                                    (row['object_id'],row['revision_id'])).fetchall()
                impacted=[]
                for old in previous:
                    impacted.extend(dict(r) for r in db.execute('SELECT id,kind,semantic_id,state FROM ontology_candidates WHERE batch_id=?',(old['batch_id'],)))
                result={'receipt':receipt,'items':items,'uncertainties':uncertainties,
                        'impact':{'previous_batches':[r['batch_id'] for r in previous],'candidates':impacted,
                                  'scope':'文档旧版本候选；未接入下游任务依赖推导。'},
                        'scope':'文档语义候选；逐字引用检查不等于语义蕴含证明。'}
                db.execute('INSERT INTO ontology_candidate_batches VALUES (?,?,?,?,?,?,?)',
                           (batch_id,document_hash,context['source_name'],context['revision_id'],encoded(raw),time.time(),'document_ontology'))
                for item in items:
                    payload=item['payload']
                    evidence={'source_name':context['source_name'],'source_revision':context['revision_id'],
                              'sha256':document_hash,'locator':'文档原文片段（见 refs）','scope':'document_ontology_candidate',
                              'object_id':context['object_id'],'revision_id':context['revision_id'],
                              'source_id':context['source_id'],'refs':item['refs'],'check':item['check'],
                              'run_id':row['id'],'baseline_hash':context['baseline']['content_hash']}
                    content_hash=checksum(encoded({'payload':payload,'evidence':evidence}))
                    key='doccandidate_'+checksum(encoded([batch_id,payload['id']]))
                    db.execute('INSERT INTO ontology_candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                               (key,batch_id,'doc_'+payload['kind'],payload['id'],encoded(payload),encoded(evidence),content_hash,'pending',None,None,None,None))
                db.execute("UPDATE kp_document_ontology_runs SET state='succeeded',result_json=?,batch_id=?,finished=?,error=NULL WHERE id=? AND attempt_token=?",
                           (encoded(result),batch_id,time.time(),row['id'],token))
                audit(db,actor['username'],'document_ontology.extracted',row['id'],{'count':len(items),'published':False})
        except Exception as exc:
            state='obsolete' if isinstance(exc,Problem) and exc.status in {403,404,409} else 'blocked' if isinstance(exc,Problem) and exc.status==422 else 'failed'
            message=str(exc) if isinstance(exc,Problem) else '文档本体处理异常；未登记候选，需显式重试。'
            receipt=receipt or getattr(exc,'model_receipt',None)
            failed_result=encoded({'receipt':receipt,'items':[],'uncertainties':[],
                'impact':{'candidates':[],'previous_batches':[]},
                'validation_error':message,'scope':'模型调用已返回，但结构或证据校验未通过；没有登记候选。'}) if receipt else None
            with self.store.transaction() as db:
                db.execute('UPDATE kp_document_ontology_runs SET state=?,error=?,result_json=?,finished=? WHERE id=? AND state=\'running\' AND attempt_token=?',
                           (state,message,failed_result,time.time(),row['id'],token))
        return True

    def inspect_candidate(self, evidence, actor, approve=False):
        self.authorize(actor)
        # Resolve only the document attached to this extraction and its authorized source.
        row=self.store.one('''SELECT r.context_json, o.name AS document_name
            FROM kp_document_ontology_runs r
            LEFT JOIN objects o ON o.id=r.object_id AND o.id=? AND o.source_id=?
              AND o.source_id=json_extract(r.context_json,'$.source_id') AND o.deleted=0
            WHERE r.id=?''',(evidence.get('object_id'),evidence.get('source_id'),evidence.get('run_id')))
        if not row:raise Problem('文档本体任务已不可用。',409)
        context=json.loads(row['context_json'])
        self.knowledge.source(context['source_id'],actor,enabled=True)
        try:self.current(context,actor)
        except Problem as exc:
            if approve:raise Problem('文档或基线已过期，禁止批准；请解析最新版本。',409) from exc
            return 'stale',row['document_name']
        if approve and evidence['check']['status'] in {'conflict','unknown'}:
            raise Problem('规则冲突或尚未具备一致性检查契约，禁止批准。',409)
        return 'current',row['document_name']

    def guard_candidate(self, evidence, actor, approve=False):
        status,_=self.inspect_candidate(evidence,actor,approve=approve)
        return status

    def retry(self,key,actor):
        self.authorize(actor,True)
        self.get(key,actor)
        row=self.store.one('SELECT * FROM kp_document_ontology_runs WHERE id=?',(key,))
        context=json.loads(row['context_json'])
        if not context.get('revision_id'):
            raise Problem('空文档或超限文档请拆分并重新扫描，不能重试原版本。',409)
        self.current(context,actor)
        self.models.config()
        with self.store.transaction() as db:
            changed=db.execute("UPDATE kp_document_ontology_runs SET state='queued',actor_id=?,error=NULL,finished=NULL WHERE id=? AND state IN ('failed','blocked')",
                               (actor['id'],key))
            if not changed.rowcount:raise Problem('只有失败或结构阻断的任务可显式重试。',409)
            audit(db,actor['username'],'document_ontology.retry',key)
        return self.get(key,actor)

    def run(self):
        while not self.stop.is_set():
            try:
                if self.step():continue
            except Exception:
                # Never print provider messages or document text.
                pass
            self.stop.wait(2)
