"""Frozen business expectations exercised through the same consumer services."""
import hashlib
import json
import time
from types import SimpleNamespace

from .store import APP_ROOT
from .kb.service import Problem, audit, encoded, uid


class SemanticQuality:
    def __init__(self,registry,retrieval,answers,requirements,queries):
        self.registry,self.retrieval,self.answers=registry,retrieval,answers
        self.requirements,self.queries,self.store=requirements,queries,registry.store
        with self.store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_semantic_quality(
                id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,idempotency_key TEXT NOT NULL,
                request_hash TEXT NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL,
                UNIQUE(actor_id,idempotency_key))''')
            db.execute("UPDATE kp_semantic_quality SET state='interrupted' WHERE state='running'")

    def suite(self,actor):
        self.registry.authorize(actor,True)
        raw=(APP_ROOT/'evaluation/golden/semantic_service_gold.json').read_bytes()
        suite=json.loads(raw)
        return suite|{'sha256':hashlib.sha256(raw).hexdigest(),'case_count':len(suite['cases'])}

    def get(self,key,actor):
        self.registry.authorize(actor,True)
        row=self.store.one('SELECT * FROM kp_semantic_quality WHERE id=? AND actor_id=?',(key,actor['id']))
        if not row:raise Problem('评测不存在或无权读取。',404)
        result=json.loads(row['payload'])
        _,_,_,status=self.registry.active(actor,result['release_id'])
        if status['generation']!=result['generation']:raise Problem('评测版本已切换，请重新运行。',409)
        self.retrieval.guard(result['release_id'],result['generation'],result.get('guard_records',[]),actor)
        return {k:v for k,v in result.items() if k!='guard_records'}|{'state':row['state']}

    def list(self,actor):
        self.registry.authorize(actor,True)
        return {'items':[{'id':r['id'],'state':r['state'],'created':r['created'],
            'summary':json.loads(r['payload']).get('summary'),'mode':json.loads(r['payload']).get('mode')}
            for r in self.store.rows('SELECT * FROM kp_semantic_quality WHERE actor_id=? ORDER BY created DESC LIMIT 30',(actor['id'],))]}

    def evaluate(self,case,actor,release_id,use_model):
        operation=case['operation']
        if operation=='ask':
            return self.answers.ask(SimpleNamespace(question=case['question'],release_id=release_id,limit=10,
                use_model=use_model,previous_id=None,idempotency_key=None),actor)
        if operation=='requirements':return self.requirements.assess(case['question'],actor,release_id)
        if operation=='retrieve':return self.retrieval.retrieve(case['question'],actor,release_id,10)
        return self.queries.preview(SimpleNamespace(**case['request'],release_id=release_id),actor)

    @staticmethod
    def checks(case,actual):
        expected=case['expected'];checks=[]
        def check(name,wanted,observed):
            checks.append({'name':name,'expected':wanted,'actual':observed,'passed':wanted==observed})
        check('error_status',expected.get('error_status'),actual.get('error_status'))
        for field in ['status','query_executed','query_suggestion','can_trial','sql','physical_existence']:
            if field in expected:check(field,expected[field],actual.get(field))
        if 'refund_query_blocked' in expected:
            assessment=actual.get('refund_assessment') or {}
            check('退款日查询阻断',expected['refund_query_blocked'],assessment.get('query_blocked'))
        records=actual.get('facts',actual.get('items',actual.get('context',{}).get('items',[])))
        ids={r.get('record_id',r.get('id')) for r in records}
        for key in expected.get('record_ids',[]):check('召回 '+key,True,key in ids)
        if expected.get('record_ids')==[]:check('未知问题无事实',0,len(ids))
        for text in expected.get('contains',[]):check('回答包含 '+text,True,text in actual.get('answer',''))
        for text in expected.get('not_contains',[]):check('回答不含 '+text,False,text in actual.get('answer',''))
        for text in expected.get('sql_contains',[]):check('SQL包含 '+text,True,text in (actual.get('sql') or ''))
        if expected.get('no_cte'):
            import sqlglot
            from sqlglot import exp
            try:valid=not bool(sqlglot.parse_one(actual.get('sql') or '',read='spark').find(exp.With))
            except Exception:valid=False
            check('SQL无CTE',True,valid)
        for code in expected.get('gap_codes',[]):check('明确缺口 '+code,True,code in {g['code'] for g in actual.get('assessment',{}).get('gaps',[])})
        for layer in expected.get('layers',[]):check('建设层次 '+layer,True,layer in {a['layer'] for a in actual.get('proposed_assets',[])})
        if case['operation']=='ask' and actual.get('facts'):
            known={c['id'] for c in actual.get('citations',[])}
            check('事实有引用',True,all(bool(f['citation_ids']) and set(f['citation_ids'])<=known for f in actual['facts']))
        if case['operation']=='requirements' and 'error_status' not in actual:
            check('未执行任务',False,actual.get('executed'))
        return checks

    def create(self,body,actor):
        suite=self.suite(actor)
        if body.expected_suite_hash!=suite['sha256']:raise Problem('黄金集摘要已变化，请刷新后运行。',409)
        row,_,records,status=self.registry.active(actor)
        request_hash=hashlib.sha256(encoded({'suite':suite['sha256'],'release':row['id'],
            'generation':status['generation'],'use_model':body.use_model}).encode()).hexdigest()
        with self.store.transaction() as db:
            previous=db.execute('SELECT id,request_hash FROM kp_semantic_quality WHERE actor_id=? AND idempotency_key=?',
                (actor['id'],body.idempotency_key)).fetchone()
            if previous:
                if previous['request_hash']!=request_hash:raise Problem('幂等键已用于其他评测内容。',409)
                return self.get(previous['id'],actor)
            if db.execute("SELECT id FROM kp_semantic_quality WHERE state='running'").fetchone():raise Problem('已有语义评测运行中。',409)
            model_config=self.answers.models.config() if body.use_model else None
            result={'id':'sq_'+uid(),'release_id':row['id'],'generation':status['generation'],
                'suite_version':suite['version'],'suite_sha256':suite['sha256'],'scope':suite['scope'],
                'mode':'real_model_fact_selection' if body.use_model else 'deterministic_services',
                'state':'running','created':time.time(),'cases':[],'guard_records':records,
                'warehouse_queries':0,'model_calls':0,'model_attempts':0,'usage':[],'published':False,
                'model':model_config['model'] if model_config else None}
            db.execute('INSERT INTO kp_semantic_quality VALUES (?,?,?,?,?,?,?)',
                (result['id'],actor['id'],body.idempotency_key,request_hash,'running',encoded(result),result['created']))
        started=time.monotonic()
        try:
            for case in suite['cases']:
                case_started=time.monotonic()
                try:actual=self.evaluate(case,actor,row['id'],body.use_model)
                except Problem as exc:actual={'error_status':exc.status,'detail':str(exc)}
                except Exception:actual={'error_status':500,'detail':'评测调用未确认完成；未自动重试。'}
                checks=self.checks(case,actual)
                if actual.get('model_receipt'):
                    result['model_calls']+=1;result['model_attempts']+=1
                    result['usage'].append(actual['model_receipt'])
                elif body.use_model and case['operation']=='ask' and actual.get('error_status')==502:
                    result['model_attempts']+=1
                result['cases'].append({'id':case['id'],'operation':case['operation'],'question':case.get('question'),
                    'request':case.get('request'),'critical':case.get('critical',False),'passed':all(c['passed'] for c in checks),
                    'checks':checks,'actual':actual,'elapsed_seconds':round(time.monotonic()-case_started,3)})
            count=len(result['cases']);passed=sum(c['passed'] for c in result['cases'])
            critical=[c for c in result['cases'] if c['critical']]
            result['summary']={'total':count,'passed':passed,'failed':count-passed,'pass_rate':passed/count,
                'critical_total':len(critical),'critical_passed':sum(c['passed'] for c in critical),'threshold':suite['threshold'],
                'accepted':passed/count>=suite['threshold'] and all(c['passed'] for c in critical)}
            self.retrieval.guard(row['id'],status['generation'],records,actor)
            result['state']='succeeded'
        except Exception:
            result.update(state='failed',error='评测期间来源、权限或版本变化，结果不可交付。')
        result.update(finished=time.time(),elapsed_seconds=round(time.monotonic()-started,3))
        with self.store.transaction() as db:
            db.execute('UPDATE kp_semantic_quality SET state=?,payload=? WHERE id=?',(result['state'],encoded(result),result['id']))
            audit(db,actor['username'],'semantic.quality_finished',result['id'],{'state':result['state']})
        return self.get(result['id'],actor)
