"""Persistent, evidenced development proposals; all generated SQL remains a draft."""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

from .store import APP_ROOT,ROOT
from .kb.service import Problem,audit,uid
from knowledge_platform.integrations.auto_ontology.prepare import prepare
from knowledge_platform.integrations.auto_ontology.adapter import validate,encoded,UPSTREAM_COMMIT

DEFAULT_SOURCE_TABLES = ['ec:dws_ec.dws_trade_order_detail']
ALLOWED_SOURCE_TABLES = {
    'ec:dwd_ec.dwd_trade_df_order_sku_detail',
    'ec:dws_ec.dws_trade_order_detail',
}
EXCLUDED_TABLES = {'ec:dwd_ec.dwd_trade_df_order_detail'}
METRIC_SOURCE_TABLE = 'ec:dws_ec.dws_trade_order_detail'
SOURCE_FIELDS = {
    'ec:dwd_ec.dwd_trade_df_order_sku_detail': [
        'dt','new_order_no','order_amt','order_create_type','order_no','order_sku_no',
        'order_status','order_time','pay_status','pay_time','sku_no','tenant_id',
    ],
    'ec:dws_ec.dws_trade_order_detail': [
        'data_dt','order_amt','order_create_type','order_no','order_sku_no','order_status',
        'order_time','pay_status','pay_time','sku_no','tenant_id',
    ],
}


def auto_ontology_enabled():
    return os.environ.get('ZHOSS_ENABLE_AUTO_ONTOLOGY') == '1'


def fingerprint(value):return hashlib.sha256(encoded(value).encode()).hexdigest()


class DevelopmentRuns:
    def __init__(self,store,ecommerce,candidates,models):
        self.store,self.ec,self.candidates,self.models=store,ecommerce,candidates,models
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_development_runs (
                id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                request_hash TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL,
                UNIQUE(actor_id,idempotency_key))''')

    def get(self,key,actor):
        row=self.store.one('SELECT * FROM kp_development_runs WHERE id=?',(key,))
        if not row or (row['actor_id']!=actor['id'] and actor['role']!='admin'):
            raise Problem('开发记录不存在或无权查看。',404)
        return json.loads(row['payload'])

    def list(self,actor):
        rows=self.store.rows('SELECT * FROM kp_development_runs ORDER BY created DESC LIMIT 100')
        return {'items':[{'id':r['id'],'state':v['state'],'requirement':v['request']['requirement'],
                          'created':r['created']} for r in rows
                         if (r['actor_id']==actor['id'] or actor['role']=='admin')
                         for v in [json.loads(r['payload'])]]}

    def _save(self,run):
        with self.store.transaction() as db:
            db.execute('UPDATE kp_development_runs SET payload=? WHERE id=?',(encoded(run),run['id']))

    def assess(self,body,actor):
        from .development_assessment import assess
        return assess(body.requirement,self.ec.catalog(actor),
                      list(dict.fromkeys(body.source_tables or DEFAULT_SOURCE_TABLES)),
                      sorted(set(body.excluded_tables)|EXCLUDED_TABLES),ALLOWED_SOURCE_TABLES)

    def create(self,body,actor):
        request=body.model_dump();token=request.pop('idempotency_key')
        excluded_request=list(dict.fromkeys(request.pop('excluded_tables',[])))
        requested=list(dict.fromkeys(request.pop('source_tables',[])))
        source_tables=requested or list(DEFAULT_SOURCE_TABLES)
        unknown=set(source_tables)-ALLOWED_SOURCE_TABLES
        unknown |= set(excluded_request)-(ALLOWED_SOURCE_TABLES|EXCLUDED_TABLES)
        if unknown:raise Problem('本轮只允许已登记的 DWD/DWS 来源表。',422)
        excluded=sorted(set(excluded_request)|EXCLUDED_TABLES)
        excluded_set=set(excluded)
        source_tables=[table for table in source_tables if table not in excluded_set]
        if not source_tables:raise Problem('排除规则不能使来源范围为空。',422)
        if METRIC_SOURCE_TABLE not in source_tables:
            raise Problem('GMV 指标的主计算来源必须包含 DWS 订单详情表。',422)
        request['source_tables']=source_tables
        request['excluded_tables']=excluded
        request_hash=fingerprint(request)
        existing=self.store.one('SELECT * FROM kp_development_runs WHERE actor_id=? AND idempotency_key=?',
                                (actor['id'],token))
        if existing:
            if existing['request_hash']!=request_hash:raise Problem('同一提交标识的需求已变化。',409)
            return json.loads(existing['payload'])
        preview=self.ec.preview(dict(request,metric_id='ec_gmv'),actor)
        assessment=self.assess(SimpleNamespace(requirement=request['requirement'],source_tables=source_tables,excluded_tables=excluded),actor)
        metric=assessment['selected_metric']
        packet=None
        if assessment['status'] in {'ready','ontology_ready'}:
            try:packet=prepare(source_tables,{table:SOURCE_FIELDS[table] for table in source_tables},
                               demo=self.ec.demo or (not os.getenv('ZHOSS_MODE') and os.getenv('ZHOSS_ENABLE_LOCAL_GRAPH') != '1'))
            except Exception:raise Problem('所需字段快照或来源摘要不可用，请先核查元数据同步。',409) from None
        evidence=[]
        for ref in [*assessment['evidence'],*(packet['evidence'] if packet else [])]:
            path=Path(ref['path'])
            if path.is_absolute():
                try:path=path.relative_to(ROOT)
                except ValueError:pass  # Explicit, hash-checked snapshot sources may be in DataGrip.
            value={'path':str(path),'locator':ref.get('locator',''),'sha256':ref['sha256']}
            if value not in evidence:evidence.append(value)
        evidence=[{'id':f'E{i+1}',**ref} for i,ref in enumerate(evidence)]
        ready=assessment['status'] in {'ready','ontology_ready'}
        run={'id':'dev_'+uid(),'state':'prepared' if ready else 'blocked','request':request,'created':time.time(),
             'mode':'ontology_only' if assessment['status']=='ontology_ready' else 'metric_development',
             'assessment':assessment,'blocking_reasons':[g['message'] for g in assessment['gaps']],
             'context':{'metric':metric,'metadata':packet,'evidence':evidence,
                        'selection':{'source_tables':source_tables,'excluded_tables':excluded,
                                     'metric_source_table':METRIC_SOURCE_TABLE,
                                     'basis':'demo-commerce-sql DWD/DWS；仅生成候选，不发布'},
                        'baseline_hash':metric['content_hash'] if metric else preview['content_hash'] if ready else None},
             'plan':None,'ontology':None,'validation':None,'candidate_batch':None,
             'receipts':[],'events':[{'stage':'assessment','message':'已准备本体抽取元数据；不生成指标SQL' if assessment['status']=='ontology_ready' else '已定位原始 GMV 版本化依据；尚未核实线上表状态' if ready else '需求需先补证或澄清，未准备 GMV 生成上下文'}],
             'published':False,'warehouse_queries':0,'graph_writes':0}
        # The preview validates the bounded date window; it is not the generated SQL.
        run['context']['timezone']=preview['timezone']
        if getattr(self,'semantic',None) and self.semantic.status(actor)['active_release']:
            recalled=self.retrieval.retrieve(request['requirement'],actor)
            run['context']['semantic_release']={'id':recalled['release_id'],'generation':recalled['generation'],
                'content_hash':recalled['content_hash'],'record_ids':[r['id'] for r in recalled['items']]}
            run['context']['recalled_knowledge']=recalled
            run['events'].append({'stage':'retrieval','message':'已复用当前正式语义发布的授权知识与证据'})
        with self.store.transaction() as db:
            existing=db.execute('SELECT * FROM kp_development_runs WHERE actor_id=? AND idempotency_key=?',
                                (actor['id'],token)).fetchone()
            if existing:
                if existing['request_hash']!=request_hash:raise Problem('同一提交标识的需求已变化。',409)
                return json.loads(existing['payload'])
            db.execute('INSERT INTO kp_development_runs VALUES (?,?,?,?,?,?)',
                       (run['id'],actor['id'],token,request_hash,encoded(run),run['created']))
            audit(db,actor['username'],'development.prepared' if ready else 'development.blocked',run['id'],{'baseline':run['context']['baseline_hash']})
        return run

    def current(self,run,actor):
        binding=run['context'].get('semantic_release')
        if binding:
            context=run['context']['recalled_knowledge']
            self.retrieval.guard(binding['id'],binding['generation'],[*context['items'],*context['relationships']],actor)
        metric=next(m for m in self.ec.catalog(actor)['items'] if m['id']=='ec_gmv')
        if metric['content_hash']!=run['context']['baseline_hash']:
            raise Problem('指标基线已变化，必须重新准备需求。',409)
        for ref in run['context']['evidence']:
            path=(ROOT/ref['path']).resolve()
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=ref['sha256']:
                raise Problem('证据来源已变化，必须重新准备需求。',409)

    def upstream(self,run,config):
        folder=self.store.home/'development'/run['id']
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        packet=folder/'metadata.json';output=folder/'ontology.json';cfg=folder/'provider.json'
        packet.write_text(encoded(run['context']['metadata']));packet.chmod(0o600)
        tables=[t for db in run['context']['metadata']['document']['data_layer']['databases']
                for schema in db['schemas'] for t in schema['tables']]
        cfg.write_text(encoded({'provider':'openai-compatible','base_url':config['base_url'],
            'model':config['model'],'api_key_env':'ZHOSS_DEVELOPMENT_MODEL_KEY',
            'max_tables':len(tables),'timeout_seconds':90}));cfg.chmod(0o600)
        interpreter=APP_ROOT/'.runtime/auto-ontology-venv/bin/python'
        if not interpreter.exists():raise Problem('缺少固定版本 Auto Ontology 独立运行环境。',503)
        try:
            result=subprocess.run([str(interpreter),str(APP_ROOT/'integrations/auto_ontology/runner.py'),
                'generate','--config',str(cfg),'--input',str(packet),'--output',str(output)],
                env=os.environ|{'ZHOSS_DEVELOPMENT_MODEL_KEY':config['api_key']},
                capture_output=True,text=True,timeout=200)
        except (OSError,subprocess.TimeoutExpired):
            raise Problem('Auto Ontology 超时或启动失败；未自动重试。',502) from None
        if result.returncode or not output.exists():
            raise Problem('Auto Ontology 未返回有效术语；本次失败，不用规则补造生成结果。',502)
        document=json.loads(output.read_text())
        receipt=json.loads(output.with_suffix('.receipt.json').read_text())
        validate(document)
        if receipt['upstream_commit']!=UPSTREAM_COMMIT or receipt['llm_calls']<1:
            raise Problem('上游回执不符合真实模型生成契约。',409)
        return document,receipt

    def generate(self,key,actor):
        run=self.get(key,actor)
        if run['state'] in {'generated','ontology_generated','blocked','validated','validation_failed','candidate_registered'}:return run
        if not auto_ontology_enabled():raise Problem('Auto Ontology 已停用；请使用来源证据、人工建模与审核发布流程。',409)
        if run['state']!='prepared':raise Problem('本次生成已执行或仍在运行；失败时请重新创建需求。',409)
        # Older prepared records also pass the current intake gate before model use.
        assessment=self.assess(SimpleNamespace(**run['request']),actor)
        if assessment['status'] not in {'ready','ontology_ready'}:
            run.update(state='blocked',assessment=assessment,blocking_reasons=[g['message'] for g in assessment['gaps']])
            self._save(run)
            return run
        if assessment['status']=='ontology_ready':
            run['mode']='ontology_only'
            run['context']['metric']=None
        config=self.models.config();self.current(run,actor)
        with self.store.transaction() as db:
            row=db.execute('SELECT payload FROM kp_development_runs WHERE id=?',(key,)).fetchone()
            if json.loads(row['payload'])['state']!='prepared':raise Problem('开发状态已变化。',409)
            run['state']='generating'
            db.execute('UPDATE kp_development_runs SET payload=? WHERE id=?',(encoded(run),key))
        try:
            document,receipt=self.upstream(run,config)
            run['ontology']=document
            run['receipts'].append(receipt)
            run['events'].append({'stage':'ontology','message':'固定版本 NVIDIA Auto Ontology 已调用模型抽取术语与属性'})
            self._save(run)
            if run.get('mode')=='ontology_only':
                self.current(run,actor)
                run['state']='ontology_generated'
                run['events'].append({'stage':'ontology','message':'仅生成本体候选；未调用SQL规划器，未执行查询'})
                self._save(run)
                return run
            tables=[t for db in document['data_layer']['databases']
                    for schema in db['schemas'] for t in schema['tables']]
            context={'requirement':run['request'],'metric':run['context']['metric'],
                     'metric_source_table':run['context']['selection']['metric_source_table'],
                     'evidence':run['context']['evidence'],
                     'ontology_terms':document['semantic_layer']['terms'],
                     'tables':tables,
                     'columns':[column for table in tables for column in table['columns']]}
            plan,plan_receipt=self.models.plan(context,config)
            run['receipts'].append({'origin':'development_planner','llm_calls':1,**plan_receipt})
            run['plan']=plan
            errors=self.check_plan(run)
            run['state']='blocked' if errors or plan.get('clarifications') else 'generated'
            run['blocking_reasons']=errors+plan.get('clarifications',[])
            run['events'].append({'stage':'plan','message':'方案需澄清或补证' if run['state']=='blocked' else '已生成带证据的语义计划、关系候选与查询草稿'})
            self._save(run)
            return run
        except Exception as exc:
            run['state']='failed'
            run['error']=str(exc) if isinstance(exc,Problem) else '生成结果不符合契约；未生成可用开发方案。'
            self._save(run)
            raise Problem(run['error'],exc.status if isinstance(exc,Problem) else 502) from None

    @staticmethod
    def check_plan(run):
        from .development_validation import Plan
        try:plan=Plan.model_validate(run['plan'])
        except Exception:return ['模型输出结构不符合开发方案契约']
        errors=[]
        if plan.metric_id!='ec_gmv':errors.append('模型选择的指标不在本轮范围')
        allowed={r['id'] for r in run['context']['evidence']}
        if not plan.evidence_ids or not set(plan.evidence_ids)<=allowed:errors.append('方案缺少有效来源证据')
        ontology_terms=run['ontology']['semantic_layer']['terms']
        roles={'order_amt':'aggregates_to','order_time':'business_time_for',
               'order_create_type':'filters','data_dt':'snapshot_for'}
        metric_source=run['context']['selection']['metric_source_table']
        source_roles={a['id']:roles.get(a['column_id'].rsplit('.',1)[-1])
                      for t in ontology_terms for a in t['columns_attributes']
                      if a['column_id'].startswith(metric_source+'.')}
        # Object-level aggregation is valid only when the object owns an amount property.
        source_roles.update({t['id']:'aggregates_to' for t in ontology_terms
                             if metric_source in t.get('represents',[])
                             if any(a['column_id'].endswith('.order_amt') for a in t['columns_attributes'])})
        for relation in plan.relations:
            if relation.source_id not in source_roles or relation.target_id!='metric:ec_gmv' or relation.predicate not in roles.values():
                errors.append('关系候选端点或类型无效')
            elif source_roles[relation.source_id]!=relation.predicate:
                errors.append('属性与指标关系角色不匹配')
            if not relation.evidence_ids or not set(relation.evidence_ids)<=allowed:errors.append('关系候选缺少有效来源证据')
        # Known business changes cannot be silently accepted, even if the model overlooks them.
        text=run['request']['requirement']
        if (any(word in text for word in ['净GMV','净gmv','仅已支付','只算支付','支付成功GMV'])
                or re.search(r'(?<!不)扣(?:除)?退款',text)):
            errors.append('需求涉及现有GMV口径变更，需要先澄清并确认')
        return list(dict.fromkeys(errors))

    def verify(self,key,actor):
        from .development_validation import verify_sql
        run=self.get(key,actor)
        if run.get('warehouse_validation',{}).get('status')=='running':
            raise Problem('真实对账正在运行，不能同时改写样例验证。',409)
        if run['state'] not in {'generated','validated','validation_failed'}:
            raise Problem('须先得到无阻断的完整方案，再执行独立验证。',409)
        self.current(run,actor)
        errors=self.check_plan(run)
        if errors:raise Problem('方案证据或本体约束不通过。',409)
        result=verify_sql(run['plan']['sql'],run['request'])
        result['layers']=[
            {'name':'结构合法性','passed':not result['sql_errors']},
            {'name':'候选端点与证据引用','passed':not errors},
            {'name':'受控 SELECT 范围','passed':not result['sql_errors']},
            {'name':'来源版本未变化','passed':True},
            {'name':'独立行为回归','passed':result['passed']},
        ]
        run['validation']=result
        run['validation_hash']=fingerprint({'plan':run['plan'],'ontology':run['ontology'],
                                            'context':run['context'],'request':run['request']})
        run['state']='validated' if result['passed'] else 'validation_failed'
        run['events'].append({'stage':'validation','message':'独立样例验数通过' if result['passed'] else '独立样例验数未通过，禁止登记候选'})
        self._save(run)
        return run

    def register(self,key,actor):
        run=self.get(key,actor)
        if run['state']=='candidate_registered':return run
        if not auto_ontology_enabled():raise Problem('Auto Ontology 已停用，暂不登记新的上游生成候选；历史记录仍可查看。',409)
        if run.get('mode')=='ontology_only' and run['state']=='ontology_generated':
            self.current(run,actor)
            validate(run['ontology'])
            run['candidate_batch']=self.candidates.import_document(SimpleNamespace(document=run['ontology'],
                source_name='Auto Ontology 本体候选（生成回执见 '+key+'）',source_revision=fingerprint(run['ontology'])),actor)
            run['state']='candidate_registered'
            run['events'].append({'stage':'candidate','message':'对象与属性已登记待审；无指标SQL、未批准或发布'})
            self._save(run)
            return run
        if run['state']!='validated' or not run['validation']['passed']:
            raise Problem('方案必须通过独立验证才能登记为待审候选。',409)
        if run.get('warehouse_validation') and not run['warehouse_validation'].get('passed'):
            raise Problem('已尝试的真实对账未通过或仍在运行，不能登记候选。',409)
        self.current(run,actor)
        if fingerprint({'plan':run['plan'],'ontology':run['ontology'],'context':run['context'],
                        'request':run['request']})!=run['validation_hash']:
            raise Problem('验证内容已变化，必须重新验证。',409)
        document=json.loads(encoded(run['ontology']))
        metric_source=run['context']['selection']['metric_source_table']
        term=next((t for t in document['semantic_layer']['terms']
                   if metric_source in t.get('represents',[]) and any(
                       a['column_id']==metric_source+'.order_amt' for a in t['columns_attributes'])),None)
        if not term:raise Problem('Auto Ontology 没有为 GMV 主来源生成金额属性，候选未登记。',409)
        tables=[t for db in document['data_layer']['databases']
                for schema in db['schemas'] for t in schema['tables']]
        columns=next(t['columns'] for t in tables if t['id']==metric_source)
        document['semantic_layer']['sql_attributes']['manual'].append({
            'id':key+'.gmv','name':'GMV','description':run['plan']['intent'],
            'sql':run['plan']['sql'],'term_id':term['id'],
            'sql_column_is':[c['id'] for c in columns]})
        run['ontology']=document
        batch=self.candidates.import_document(SimpleNamespace(document=document,
            source_name='需求开发模型产物（生成回执见 '+key+'）',source_revision=fingerprint(document)),actor)
        run['candidate_batch']=batch
        run['state']='candidate_registered'
        run['events'].append({'stage':'candidate','message':'已登记为待审候选；尚未批准、发布或写入SPG'})
        self._save(run)
        return run
