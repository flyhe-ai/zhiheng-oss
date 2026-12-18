"""Shared-context requirement routing and reviewable warehouse task packages."""
import json
import re
import time
from types import SimpleNamespace
from .semantic_registry import digest
from .development_assessment import assess
from .development_runs import ALLOWED_SOURCE_TABLES,EXCLUDED_TABLES
from .kb.service import Problem,encoded


class SemanticRequirements:
    def __init__(self,registry,retrieval):
        self.registry,self.retrieval,self.store=registry,retrieval,registry.store
        with self.store.connect() as db:db.execute('''CREATE TABLE IF NOT EXISTS kp_semantic_requirements(
            id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL)''')

    def get(self,key,actor):
        row=self.store.one('SELECT * FROM kp_semantic_requirements WHERE id=?',(key,))
        if not row or row['actor_id']!=actor['id']:raise Problem('需求任务包不存在或无权查看。',404)
        value=json.loads(row['payload']);context=value['context']
        self.retrieval.guard(value['release_id'],context['generation'],[*context['items'],*context['relationships']],actor)
        return value

    def assess(self,question,actor,release_id=None):
        context=self.retrieval.retrieve(question,actor,release_id,10)
        _,_,records,_=self.registry.active(actor,context['release_id'])
        metrics=[r['metric'] for r in records if r.get('metric')]
        if not {'ec_gmv','ec_refund_amount'}<={m['id'] for m in metrics}:raise Problem('授权发布缺少必要口径或缺口定义。',409)
        assessment=assess(question,{'items':metrics},['ec:dws_ec.dws_trade_order_detail'],sorted(EXCLUDED_TABLES),ALLOWED_SOURCE_TABLES)
        status={'ready':'reuse','ontology_ready':'needs_evidence','needs_discovery':'development_required','needs_evidence':'needs_evidence',
                'needs_confirmation':'needs_confirmation','unsupported':'unsupported'}[assessment['status']]
        if status=='unsupported' and context['items'] and re.search(r'日报|报表|指标|开发|率|订单',question):status='needs_evidence'
        package=[]
        if status=='development_required':
            package=[{'layer':layer,'name':None,'state':'proposed','purpose':purpose,'executable':False} for layer,purpose in [
                ('SOURCE','核实源系统是否采集、业务主键、事件及授权范围'),
                ('ODS','设计源字段保真接入、全量/增量、删除语义与分区'),
                ('DIM','确认维度身份、历史变化和关联有效期'),
                ('DWD','定义业务事件或事实粒度、去重、状态与金额时间'),
                ('DWS','按已确认指标和维度聚合，验证关联放大及金额守恒')]]
        key='req_'+digest({'question':question,'release':context['release_id'],'generation':context['generation'],'actor':actor['id']})[:32]
        value={'id':key,'question':question,'status':status,'release_id':context['release_id'],'context':context,
            'assessment':assessment,'physical_existence':'unknown','sql':None,'executed':False,'published':False,
            'proposed_assets':package,
            'missing_contracts':[] if status=='reuse' else ['源系统与采集范围','业务身份及去重粒度','事件时间、成功时间与快照语义','金额单位及NULL/负数规则','维度关联键、基数与分摊规则'],
            'acceptance_cases':['字段、类型与来源版本一致','多商品行及重复事件不重复计数/计款','NULL、空集、负金额保持约定',
                '跨日边界及快照隔离','关联前后行数与金额守恒','独立预期、真实引擎与结果对账'],
            'next_steps':assessment['next_steps'],'created':time.time(),
            'notice':'任务包是待核实和待执行方案；没有创建表、采集数据、写数仓或发布调度。'}
        with self.store.transaction() as db:db.execute('INSERT OR IGNORE INTO kp_semantic_requirements VALUES (?,?,?,?)',
            (key,actor['id'],encoded(value),value['created']))
        return self.get(key,actor)
