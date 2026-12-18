"""SQL-free metric contracts compiled to bounded read-only per-fact aggregates."""
import json
import re
import secrets
import threading
import time
from datetime import date,timedelta
from decimal import Decimal,InvalidOperation
from fastapi import Request
from pydantic import BaseModel,ConfigDict,Field
from .semantic_registry import digest
from .source_connectors import TABLE,EXCLUDED
from .kb.service import Problem,encoded,uid,audit
from .kb.auth import digest as token_digest,principal
from .warehouse import WarehouseError

FIELD=re.compile(r'[a-z_][a-z0-9_]*\Z')


def gmv_contract(dimensions=True):
    return {'table':'dws_ec.dws_trade_order_detail','aggregation':'sum','measure':'order_amt',
        'event_time':'order_time','partition':'data_dt','unit':'元','scale':2,'unique_by':[],
        'filters':[{'field':'order_create_type','op':'ne','value':10}],
        'dimensions':({'tenant':{'field':'tenant_id','identity':'tenant_id'},
            'category_l1':{'field':'first_category_id','identity':'first_category_id'}} if dimensions else {})}


class MetricRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    metric_ids:list[str]=Field(min_length=1,max_length=6)
    dimension_ids:list[str]=Field(default_factory=list,max_length=3)
    start:str=Field(max_length=10)
    end:str=Field(max_length=10)
    partition:str=Field(max_length=10)
    release_id:str|None=Field(default=None,max_length=80)
    filters:dict[str,list[str]]=Field(default_factory=dict)
    expected_plan_hash:str|None=Field(default=None,max_length=64)
    idempotency_key:str|None=Field(default=None,min_length=8,max_length=100)
    approval_token:str|None=Field(default=None,min_length=20,max_length=200)
    conversation_id:str|None=Field(default=None,min_length=8,max_length=200)


class MetricApprovalRequest(MetricRequest):
    plan_hash:str=Field(min_length=64,max_length=64)
    integration_token_id:str|None=Field(default=None,min_length=36,max_length=80)
    source_request_id:str|None=Field(default=None,min_length=8,max_length=100)
    local_source_request_id:str|None=Field(default=None,min_length=8,max_length=100)
    conversation_version:int|None=Field(default=None,ge=1)


class QueryPolicy(BaseModel):
    model_config=ConfigDict(extra='forbid')
    release_id:str
    metric_ids:list[str]=Field(min_length=1,max_length=6)
    dimension_ids:list[str]=Field(default_factory=list,max_length=3)
    start:str
    end:str
    partition:str
    max_rows:int=Field(ge=1,le=500)
    daily_runs:int=Field(default=10,ge=1,le=100)


class QueryToken(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=2,max_length=100)
    days:int=Field(ge=1,le=30)
    policy:QueryPolicy


def field(value):
    if not isinstance(value,str) or not FIELD.fullmatch(value):raise Problem('指标字段标识无效。',400)
    return value


def literal(value):
    if type(value) is int:return str(value)
    if not isinstance(value,str) or len(value)>200:raise Problem('筛选值类型或长度不支持。',400)
    # Reject characters with dialect-dependent backslash escaping.
    if any(c in value for c in ['\\','\x00','\r','\n']):raise Problem('筛选值含不支持字符。',400)
    return "'"+value.replace("'","''")+"'"


def validate_spec(spec):
    if not isinstance(spec,dict):raise Problem('指标缺少结构化查询契约。',409)
    required={'table','aggregation','event_time','partition','unit','dimensions','filters','unique_by'}
    allowed=required|{'measure','scale','identity','negative_policy'}
    if set(spec)-allowed or not required<=set(spec):raise Problem('指标查询契约字段不完整。',400)
    if not isinstance(spec['table'],str) or not TABLE.fullmatch(spec['table']) or spec['table']==EXCLUDED:
        raise Problem('指标来源不在授权表范围。',400)
    for key in ['event_time','partition']:field(spec[key])
    if spec['aggregation'] not in {'sum','count_distinct'}:raise Problem('指标聚合类型不支持。',400)
    if spec['unit'] not in {'元','分','个','笔'}:raise Problem('指标单位不支持。',400)
    if spec['aggregation']=='sum':
        field(spec.get('measure'))
        if type(spec.get('scale',2)) is not int or not 0<=spec.get('scale',2)<=6:raise Problem('金额精度无效。',400)
    else:
        if not isinstance(spec.get('identity'),list) or not spec['identity']:raise Problem('去重计数需完整业务身份。',400)
        for key in spec['identity']:field(key)
    if not isinstance(spec['unique_by'],list):raise Problem('事实粒度需显式说明。',400)
    for key in spec['unique_by']:field(key)
    if not isinstance(spec['dimensions'],dict) or len(spec['dimensions'])>30:raise Problem('维度映射格式无效。',400)
    for key,value in spec['dimensions'].items():
        if not isinstance(value,dict) or set(value)!={'field','identity'} or not isinstance(value['identity'],str):raise Problem('维度需字段及身份约定。',400)
        field(value['field'])
    if not isinstance(spec['filters'],list) or len(spec['filters'])>20:raise Problem('指标过滤格式无效。',400)
    for f in spec['filters']:
        if not isinstance(f,dict) or set(f)!={'field','op','value'} or f['op'] not in {'eq','ne','in','gt','ge','lt','le'}:raise Problem('指标过滤不受支持。',400)
        field(f['field'])
        for v in (f['value'] if f['op']=='in' and isinstance(f['value'],list) else [f['value']]):literal(v)
        if f['op']=='in' and (not isinstance(f['value'],list) or not 1<=len(f['value'])<=50):raise Problem('IN过滤需1–50个值。',400)
    if spec.get('negative_policy','allow') not in {'allow','reject'}:raise Problem('负值策略无效。',400)
    return spec


def identity(keys):
    # Length-prefixed identities cannot collide when key values contain separators.
    terms=["CONCAT(CAST(LENGTH(CAST("+field(k)+" AS STRING)) AS STRING), ':', CAST("+k+" AS STRING))" for k in keys]
    return 'CONCAT('+", '|', ".join(terms)+')' if len(terms)>1 else terms[0]


def compile_metric(spec,request,*,date_template=False):
    validate_spec(spec)
    dims=[spec['dimensions'][d]['field'] for d in request['dimension_ids']]
    day='CAST('+spec['event_time']+' AS DATE)'
    # Only the three dates can be parameters in a non-executable chat draft.
    def date_term(key):
        value=request[key]
        if value is None and date_template:
            return ':'+('end_exclusive' if key=='end' else key)
        if key=='end':value=(date.fromisoformat(value)+timedelta(days=1)).isoformat()
        return literal(value)
    filters=[spec['partition']+' = '+date_term('partition'),
        spec['event_time']+' >= '+date_term('start'),spec['event_time']+' < '+date_term('end')]
    ops={'eq':'=','ne':'<>','gt':'>','ge':'>=','lt':'<','le':'<='}
    for f in spec['filters']:
        value='('+', '.join(literal(v) for v in f['value'])+')' if f['op']=='in' else literal(f['value'])
        filters.append(f['field']+' '+('IN' if f['op']=='in' else ops[f['op']])+' '+value)
    for dim,values in request['filters'].items():filters.append(spec['dimensions'][dim]['field']+' IN ('+', '.join(literal(v) for v in values)+')')
    if spec['aggregation']=='sum':
        measure=spec['measure'];scale=spec.get('scale',2);converted='TRY_CAST('+measure+' AS DECIMAL(38,'+str(scale)+'))'
        value='SUM('+converted+')'
        invalid=measure+' IS NOT NULL AND '+converted+' IS NULL'
        if spec.get('negative_policy')=='reject':invalid='('+invalid+') OR '+converted+' < 0'
        null=measure+' IS NULL'
    else:
        keys=spec['identity'];bad=' OR '.join('('+k+" IS NULL OR TRIM(CAST("+k+" AS STRING)) = '')" for k in keys)
        value='COUNT(DISTINCT CASE WHEN '+bad+' THEN NULL ELSE '+identity(keys)+' END)'
        invalid=bad;null=bad
    unique=spec['unique_by'];duplicate='0';missing='0'
    if unique:
        duplicate='COUNT(*) - COUNT(DISTINCT '+identity(unique)+')'
        missing='SUM(CASE WHEN '+' OR '.join(k+" IS NULL OR TRIM(CAST("+k+" AS STRING)) = ''" for k in unique)+' THEN 1 ELSE 0 END)'
    select=[day+' AS business_date',*[f+' AS d'+str(i) for i,f in enumerate(dims)],value+' AS value',
        'COUNT(*) AS source_rows','SUM(CASE WHEN '+null+' THEN 1 ELSE 0 END) AS null_values',
        'SUM(CASE WHEN '+invalid+' THEN 1 ELSE 0 END) AS invalid_values',duplicate+' AS duplicate_values',missing+' AS missing_identity']
    return ('SELECT '+('\n     ,'.join(select))+'\nFROM '+spec['table']+'\nWHERE '+('\n  AND '.join(filters))+
        '\nGROUP BY '+', '.join([day,*dims])+'\nORDER BY '+', '.join(['business_date',*['d'+str(i) for i in range(len(dims))]])+'\nLIMIT 501')


def integrity_sql(spec,sql):
    keys=spec['unique_by']
    if not keys:return None
    where=sql.split('\nFROM ',1)[1].split('\nGROUP BY ',1)[0]
    bad=' OR '.join(k+" IS NULL OR TRIM(CAST("+k+" AS STRING)) = ''" for k in keys)
    return ('SELECT COUNT(*) - COUNT(DISTINCT '+identity(keys)+') AS duplicate_values\n'
        '     ,SUM(CASE WHEN '+bad+' THEN 1 ELSE 0 END) AS missing_identity\nFROM '+where+'\nLIMIT 1')


class MetricQueries:
    def __init__(self,registry,warehouse,access):
        self.registry,self.store,self.warehouse,self.access=registry,registry.store,warehouse,access
        self.harness_approval_source = None
        self.chat_history = None
        self.stop=threading.Event();self.thread=threading.Thread(target=self.loop,daemon=True)
        with self.store.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS kp_metric_runs(id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,
              credential TEXT NOT NULL,plan TEXT NOT NULL,plan_hash TEXT NOT NULL,state TEXT NOT NULL,
              result TEXT,error TEXT,created REAL NOT NULL,finished REAL,idempotency_key TEXT,
              UNIQUE(actor_id,idempotency_key));''')
            if 'attempt_token' not in {r['name'] for r in db.execute('PRAGMA table_info(kp_metric_runs)')}:
                db.execute('ALTER TABLE kp_metric_runs ADD COLUMN attempt_token TEXT')
            if 'approval_id' not in {r['name'] for r in db.execute('PRAGMA table_info(kp_metric_runs)')}:
                db.execute('ALTER TABLE kp_metric_runs ADD COLUMN approval_id TEXT')
            db.executescript('''CREATE TABLE IF NOT EXISTS kp_metric_approvals(
              id TEXT PRIMARY KEY,token_hash TEXT UNIQUE NOT NULL,actor_id TEXT NOT NULL,session_hash TEXT NOT NULL,
              integration_token_id TEXT,conversation_id TEXT NOT NULL,plan_hash TEXT NOT NULL,
              created REAL NOT NULL,expires REAL NOT NULL,consumed REAL,run_id TEXT);''')
            db.execute('BEGIN IMMEDIATE')
            approval_columns = {r['name'] for r in db.execute('PRAGMA table_info(kp_metric_approvals)')}
            if 'source_request_id' not in approval_columns:
                db.execute('ALTER TABLE kp_metric_approvals ADD COLUMN source_request_id TEXT')
                db.execute('ALTER TABLE kp_metric_approvals ADD COLUMN source_fingerprint TEXT')
            if 'local_source_request_id' not in approval_columns:
                db.execute('ALTER TABLE kp_metric_approvals ADD COLUMN local_source_request_id TEXT')
            if 'conversation_version' not in approval_columns:
                db.execute('ALTER TABLE kp_metric_approvals ADD COLUMN conversation_version INTEGER')
            db.execute('''CREATE INDEX IF NOT EXISTS kp_metric_approval_chat_source
                ON kp_metric_approvals(actor_id,conversation_id,local_source_request_id)
                WHERE local_source_request_id IS NOT NULL''')
            db.execute("UPDATE kp_metric_runs SET state='outcome_unknown',error='服务中断，未确认远端状态；不自动重试。' WHERE state='running'")

    def definitions(self,actor):
        row,_,records,status=self.registry.active(actor)
        output={}
        gmv=next((r for r in records if r['id']=='ec_gmv' and r['queryable']),None)
        if gmv:
            output['ec_gmv']={'record':gmv,'spec':validate_spec(gmv.get('query_contract') or gmv_contract(False))}
        for r in records:
            if r['kind']=='metric' and r['maturity']=='confirmed' and r.get('governed_revision') and isinstance(r['definition'],dict) and r['definition'].get('query'):
                output[r['id']]={'record':r,'spec':validate_spec(r['definition']['query'])}
        return row,status,output

    def catalog(self,actor):
        row,status,defs=self.definitions(actor)
        if actor.get('credential_kind')=='integration':
            allowed=(actor.get('policy') or {}).get('metric_ids',[]);defs={k:v for k,v in defs.items() if k in allowed}
        return {'release_id':row['id'],'generation':status['generation'],'items':[{'id':k,'name':v['record']['name'],
            'unit':v['spec']['unit'],'dimensions':list(v['spec']['dimensions']),'evidence':v['record']['evidence'],
            'aggregation':v['spec']['aggregation'],'additivity':'non_additive_over_groups' if v['spec']['aggregation']=='count_distinct' else 'additive_only_when_groups_partition_facts',
            'definition':v['record']['definition']} for k,v in defs.items()]}

    def preview(self,body,actor):
        row,status,defs=self.definitions(actor)
        if body.release_id and body.release_id!=row['id']:raise Problem('请求语义版本已改变。',409)
        if len(set(body.metric_ids))!=len(body.metric_ids) or len(set(body.dimension_ids))!=len(body.dimension_ids):raise Problem('指标或维度不能重复。',400)
        try:
            start,end,part=[date.fromisoformat(v) for v in [body.start,body.end,body.partition]]
            if any(len(v)!=10 for v in [body.start,body.end,body.partition]) or start>end or (end-start).days>=31 or end>part:raise ValueError()
        except ValueError:raise Problem('业务日期需标准日期、最多31天，且不晚于单一快照。',400) from None
        if set(body.metric_ids)-set(defs):raise Problem('所选指标缺少当前已审核的查询契约。',409)
        if set(body.filters)-set(body.dimension_ids):raise Problem('筛选维度必须包含在输出维度中。',400)
        if any(not isinstance(v,list) or not 1<=len(v)<=50 for v in body.filters.values()):raise Problem('维度筛选需1–50个值。',400)
        request=body.model_dump(exclude={'expected_plan_hash','idempotency_key','release_id','approval_token','conversation_id'})
        queries=[];dimension_identity={}
        for key in body.metric_ids:
            spec=defs[key]['spec']
            if set(body.dimension_ids)-set(spec['dimensions']):raise Problem('指标没有该维度的已审核映射；不能猜测关联或分摊。',409)
            for dim in body.dimension_ids:
                ident=spec['dimensions'][dim]['identity']
                if dim in dimension_identity and dimension_identity[dim]!=ident:raise Problem('多指标维度身份不一致。',409)
                dimension_identity[dim]=ident
            queries.append({'metric_id':key,'spec':spec,'sql':compile_metric(spec,request),'record_hash':digest(defs[key]['record'])})
            queries[-1]['integrity_sql']=integrity_sql(spec,queries[-1]['sql'])
        binding={'release_id':row['id'],'generation':status['generation'],'content_hash':row['content_hash']}
        plan={'request':request,'binding':binding,'queries':queries,'max_rows':500,'timezone':'Asia/Shanghai',
            'merge_policy':'aggregate_each_fact_then_full_outer_merge_preserve_null','executed':False}
        policy=self.access.check_preview(actor,plan)
        if policy:plan['max_rows']=policy['max_rows']
        plan['plan_hash']=digest(plan)
        return plan

    def actor(self,credential):
        user=self.store.one('SELECT * FROM users WHERE id=?',(credential['id'],))
        if not user:raise Problem('查询身份已失效。',401)
        actor=principal(user)|{k:v for k,v in credential.items() if k in {'credential_kind','token_id','scopes','policy'}}
        self.registry.authorize(actor)
        return actor

    def guard(self,plan,actor,execute=False,run_id=None):
        current=self.preview(MetricRequest(**plan['request'],release_id=plan['binding']['release_id']),actor)
        if not 1<=plan['max_rows']<=current['max_rows']:raise Problem('查询行数授权已缩小。',403)
        current['max_rows']=plan['max_rows'];current['plan_hash']=digest({k:v for k,v in current.items() if k!='plan_hash'})
        if current['plan_hash']!=plan['plan_hash']:raise Problem('查询发布或证据已改变。',409)
        if execute:
            approval=self.store.one('''SELECT a.* FROM kp_metric_approvals a
              JOIN kp_metric_runs r ON r.approval_id=a.id AND r.id=a.run_id AND r.actor_id=a.actor_id
              WHERE a.run_id=? AND a.actor_id=? AND a.integration_token_id IS ?
                AND a.plan_hash=? AND a.consumed IS NOT NULL''',
              (run_id,actor['id'],actor.get('token_id') if actor.get('credential_kind')=='integration' else None,plan['plan_hash']))
            if not run_id or not approval:raise Problem('查询缺少绑定用户、会话和当前计划的一次性批准。',403)
            if approval['source_request_id'] or approval['local_source_request_id']:
                with self.store.connect() as db:
                    self.check_chat_approval_session(db, approval, approval['session_hash'])
                self._verify_chat_source(approval, actor, plan)
            if actor.get('credential_kind')=='integration':self.access.check_preview(actor,plan)
            else:self.registry.ec.authorize(actor,execute=True)

    def issue_approval(self,body,actor,session_token):
        if actor.get('credential_kind')!='cookie' or actor['role'] not in {'admin','reviewer'}:
            raise Problem('一次性批准只能由登录页面中的审核人签发。',403)
        if not session_token or not body.conversation_id:raise Problem('需要有效页面会话和对话标识。',401)
        request=MetricRequest(**body.model_dump(include=set(MetricRequest.model_fields),
            exclude={'approval_token','conversation_id','expected_plan_hash','idempotency_key'}))
        execute_actor=self.access.actor_for_token(body.integration_token_id) if body.integration_token_id else actor
        if execute_actor['id']!=actor['id']:raise Problem('批准人必须与执行令牌绑定到同一用户。',403)
        plan=self.preview(request,execute_actor)
        if body.plan_hash!=plan['plan_hash']:raise Problem('预览计划已变化，请刷新后重新确认。',409)
        if body.source_request_id and body.local_source_request_id:
            raise Problem('每次批准只能关联一条聊天来源。',400)
        session_hash = token_digest(session_token)
        source_fingerprint = conversation_version = None
        chat_source = body.source_request_id or body.local_source_request_id
        if chat_source:
            if body.integration_token_id:
                raise Problem('聊天批准只适用于原知衡登录。',403)
            with self.store.connect() as db:
                conversation_version = self.open_chat_version(db, actor['id'], body.conversation_id, body.conversation_version)
            source_fingerprint = self.chat_source_fingerprint(
                actor, session_hash, body.conversation_id, body.source_request_id, body.local_source_request_id, plan)
        elif body.conversation_version is not None:
            raise Problem('聊天批准需要绑定查询建议的原始轮次。',409)
        token='zha_'+secrets.token_urlsafe(36);key='ma_'+uid();now=time.time();expires=now+60
        with self.store.transaction() as db:
            if chat_source:
                self.open_chat_version(db, actor['id'], body.conversation_id, conversation_version)
            elif db.execute('SELECT 1 FROM kp_chat_conversations WHERE actor_id=? AND conversation_id=?',
                            (actor['id'], body.conversation_id)).fetchone():
                raise Problem('请刷新对话，从原查询建议预览并批准。',409)
            db.execute('DELETE FROM kp_metric_approvals WHERE consumed IS NULL AND expires<=?',(now,))
            db.execute('''INSERT INTO kp_metric_approvals(id,token_hash,actor_id,session_hash,integration_token_id,
                conversation_id,plan_hash,created,expires,source_request_id,source_fingerprint,
                local_source_request_id,conversation_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (key,token_digest(token),actor['id'],session_hash,execute_actor.get('token_id'),
                 body.conversation_id,plan['plan_hash'],now,expires,body.source_request_id,source_fingerprint,
                 body.local_source_request_id,conversation_version))
            audit(db,actor['username'],'metric.query_approved',key,{'conversation_id':body.conversation_id,
                'integration_token_id':execute_actor.get('token_id'),'plan_hash':plan['plan_hash'],'expires':expires})
        return {'approval_token':token,'expires':expires,'conversation_id':body.conversation_id,'plan_hash':plan['plan_hash'],
            'notice':'一次性批准仅适用于此用户、对话、查询计划及执行令牌，60秒后失效。'}

    @staticmethod
    def open_chat_version(db, actor_id, conversation_id, expected=None):
        row = db.execute('SELECT state,version FROM kp_chat_conversations WHERE actor_id=? AND conversation_id=?',
                         (actor_id, conversation_id)).fetchone()
        if not row or row['state'] != 'open' or (expected is not None and row['version'] != expected):
            raise Problem('会话已关闭或已更新，请重新打开并预览。',409)
        return row['version']

    def check_chat_approval_session(self, db, approval, session_hash, *, require_open=True):
        valid = db.execute('SELECT 1 FROM sessions WHERE user_id=? AND token_hash=? AND expires>?',
                           (approval['actor_id'], session_hash, time.time())).fetchone()
        if approval['session_hash'] != session_hash or not valid:
            raise Problem('该批准只适用于原知衡登录。',403)
        # Pre-directory P3 approvals were issued to the original, first open lifetime.
        if require_open:
            self.open_chat_version(db, approval['actor_id'], approval['conversation_id'], approval['conversation_version'] or 1)

    def chat_source_fingerprint(self, actor, session_hash, conversation_id, harness_source, local_source, plan):
        if actor.get('credential_kind') != 'cookie':
            raise Problem('聊天批准只适用于原知衡登录。',403)
        if harness_source:
            if not self.harness_approval_source:
                raise Problem('试点批准来源不可用。',403)
            return self.harness_approval_source(actor, session_hash, conversation_id, harness_source, plan)
        row = self.store.one('''SELECT answer_id,verified_question FROM kp_chat_history_turns
            WHERE actor_id=? AND conversation_id=? AND request_id=? AND harness=0''',
            (actor['id'], conversation_id, local_source))
        if not row or not self.chat_history:
            raise Problem('查询建议与本对话的来源轮不匹配。',409)
        answer = self.chat_history.answers().get(row['answer_id'], actor)
        suggestion = answer.get('query_suggestion') or {}
        if (suggestion.get('status') != 'ready' or suggestion.get('blocked_metric_ids')
                or answer.get('query_executed') is not False or answer.get('question') != row['verified_question']
                or answer.get('generation') != plan['binding']['generation']):
            raise Problem('原查询建议已失效，请重新提问。',409)
        query = MetricRequest(**suggestion['request'])
        if query.release_id != plan['binding']['release_id'] or query.model_dump(include=set(plan['request'])) != plan['request']:
            raise Problem('查询计划与原聊天建议不匹配。',409)
        return digest([conversation_id, local_source, row['answer_id'], suggestion, answer['generation'], plan['plan_hash']])

    def _verify_chat_source(self, approval, actor, plan):
        fingerprint = self.chat_source_fingerprint(actor, approval['session_hash'], approval['conversation_id'],
            approval['source_request_id'], approval['local_source_request_id'], plan)
        if fingerprint != approval['source_fingerprint']:
            raise Problem('审批后来源轮或查询计划已变化。',409)

    def restore_chat_run(self, actor, session_hash, conversation_id, request_id):
        approval = self.store.one('''SELECT a.* FROM kp_metric_approvals a
            JOIN kp_metric_runs r ON r.approval_id=a.id AND r.id=a.run_id AND r.actor_id=a.actor_id AND r.plan_hash=a.plan_hash
            WHERE a.actor_id=? AND a.session_hash=? AND a.conversation_id=? AND a.local_source_request_id=?
              AND a.consumed IS NOT NULL AND a.integration_token_id IS NULL''',
            (actor['id'], session_hash, conversation_id, request_id))
        if not approval:
            return {}
        try:
            self.registry.ec.authorize(actor, execute=True)
            run = self.get(approval['run_id'], actor)
            self._verify_chat_source(approval, actor, run['plan'])
        except Problem:
            return {}
        return {'executionStarted': True, 'run': run}

    def enqueue(self,body,actor,session_token=None):
        plan=self.preview(body,actor);self.guard(plan,actor)
        if body.expected_plan_hash!=plan['plan_hash'] or not body.idempotency_key:raise Problem('先预览并携带当前摘要与幂等键。',409)
        key='mq_'+uid();now=time.time()
        credential={k:actor[k] for k in ['id','credential_kind','token_id','scopes','policy'] if k in actor}
        with self.store.transaction() as db:
            old=db.execute('SELECT * FROM kp_metric_runs WHERE actor_id=? AND idempotency_key=?',(actor['id'],body.idempotency_key)).fetchone()
            approval=db.execute('''SELECT a.* FROM kp_metric_approvals a JOIN sessions s ON s.token_hash=a.session_hash
                WHERE a.token_hash=? AND a.actor_id=? AND a.integration_token_id IS ? AND a.conversation_id=?
                  AND a.plan_hash=? AND (a.expires>? OR a.run_id IS NOT NULL) AND s.user_id=a.actor_id AND s.expires>?''',
                (token_digest(body.approval_token or ''),actor['id'],actor.get('token_id') if actor.get('credential_kind')=='integration' else None,
                 body.conversation_id or '',plan['plan_hash'],now,now)).fetchone()
            if approval and (approval['source_request_id'] or approval['local_source_request_id']):
                self.check_chat_approval_session(db, approval, token_digest(session_token or ''),
                                                 require_open=approval['consumed'] is None)
                self._verify_chat_source(approval, actor, plan)
                previous_run = db.execute('''SELECT run_id FROM kp_metric_approvals WHERE actor_id=?
                    AND conversation_id=? AND (source_request_id=? OR local_source_request_id=?)
                    AND run_id IS NOT NULL''', (approval['actor_id'], approval['conversation_id'],
                    approval['source_request_id'], approval['local_source_request_id'])).fetchone()
                if previous_run and (not old or old['approval_id'] != approval['id']):
                    raise Problem('该来源轮已有运行回执，请查看原回执。',409)
            elif approval and approval['consumed'] is None and db.execute(
                    'SELECT 1 FROM kp_chat_conversations WHERE actor_id=? AND conversation_id=?',
                    (actor['id'], body.conversation_id)).fetchone():
                # Older chat clients could issue unscoped approvals before the directory existed.
                raise Problem('请在原对话重新预览并批准查询。',409)
            if old:
                if old['plan_hash']!=plan['plan_hash'] or old['credential']!=encoded(credential):raise Problem('幂等键已用于其他计划或凭据。',409)
                if not approval:raise Problem('已使用的批准只能重放原查询幂等键。',403)
                if approval['consumed'] is not None and (old['approval_id']!=approval['id'] or approval['run_id']!=old['id']):
                    raise Problem('已使用的批准只能重放原查询幂等键。',403)
                if approval['consumed'] is None:
                    if (approval['source_request_id'] or approval['local_source_request_id'] or db.execute(
                            '''SELECT 1 FROM kp_metric_approvals WHERE id=? AND
                               (source_request_id IS NOT NULL OR local_source_request_id IS NOT NULL)''',
                            (old['approval_id'],)).fetchone()):
                        raise Problem('聊天回执必须重放原批准与原查询幂等键。',409)
                    if approval['expires']<=now:raise Problem('一次性批准已过期。',403)
                    db.execute('UPDATE kp_metric_approvals SET consumed=?,run_id=? WHERE id=? AND consumed IS NULL',(now,old['id'],approval['id']))
                key=old['id']
            else:
                if not approval:raise Problem('缺少有效的一次性人工批准，或批准与用户、对话、计划不匹配。',403)
                if approval['consumed'] is not None or approval['expires']<=now:raise Problem('一次性批准已使用或已过期。',403)
                if actor.get('credential_kind')!='integration':self.registry.ec.authorize(actor,execute=True)
                db.execute("INSERT INTO kp_metric_runs(id,actor_id,credential,plan,plan_hash,state,created,idempotency_key) VALUES (?,?,?,?,?,'queued',?,?)",(key,actor['id'],encoded(credential),encoded(plan),plan['plan_hash'],now,body.idempotency_key))
                db.execute('UPDATE kp_metric_runs SET approval_id=? WHERE id=?',(approval['id'],key))
                db.execute('UPDATE kp_metric_approvals SET consumed=?,run_id=? WHERE id=? AND consumed IS NULL',(now,key,approval['id']))
                audit(db,actor['username'],'metric.queued',key,{'release':plan['binding']['release_id'],
                    'approval_id':approval['id'],'conversation_id':body.conversation_id,'plan_hash':plan['plan_hash']})
        return self.get(key,actor)

    def enqueue_human(self,body,actor,session_token,conversation_id):
        request_data=body.model_dump(exclude={'expected_plan_hash','idempotency_key','approval_token','conversation_id'})
        plan=self.preview(MetricRequest(**request_data),actor)
        approval=self.issue_approval(MetricApprovalRequest(**request_data,plan_hash=plan['plan_hash'],
            conversation_id=conversation_id),actor,session_token)
        approved=MetricRequest(**request_data,expected_plan_hash=plan['plan_hash'],
            idempotency_key=body.idempotency_key,approval_token=approval['approval_token'],conversation_id=conversation_id)
        return self.enqueue(approved,actor,session_token)

    def get(self,key,actor):
        row=self.store.one('SELECT * FROM kp_metric_runs WHERE id=? AND actor_id=?',(key,actor['id']))
        if not row:raise Problem('查询回执不存在。',404)
        cred=json.loads(row['credential'])
        if actor.get('credential_kind')=='integration' and cred.get('token_id')!=actor.get('token_id'):raise Problem('查询回执不属于该令牌。',404)
        plan=json.loads(row['plan']);self.guard(plan,actor)
        approved=self.store.one('''SELECT a.id,a.conversation_id,a.plan_hash,a.created,a.consumed,a.integration_token_id,u.username
            FROM kp_metric_approvals a JOIN users u ON u.id=a.actor_id WHERE a.id=? AND a.run_id=?''',
            (row['approval_id'],key)) if row['approval_id'] else None
        return {'id':key,'state':row['state'],'plan':plan,'result':json.loads(row['result']) if row['result'] else None,
            'error':row['error'],'created':row['created'],'finished':row['finished'],
            'approval':({'id':approved['id'],'approved_by':approved['username'],'conversation_id':approved['conversation_id'],
                'plan_hash':approved['plan_hash'],'approved_at':approved['created'],'consumed_at':approved['consumed'],
                'integration_token_id':approved['integration_token_id']} if approved else None)}

    def step(self,run_id=None):
        with self.store.transaction() as db:
            row=db.execute("SELECT * FROM kp_metric_runs WHERE state='queued'"+(' AND id=?' if run_id else '')+' ORDER BY created LIMIT 1',
                (run_id,) if run_id else ()).fetchone()
            if not row:return False
            row=dict(row);row['attempt_token']=uid()
            db.execute("UPDATE kp_metric_runs SET state='running',attempt_token=? WHERE id=?",(row['attempt_token'],row['id']))
        plan=json.loads(row['plan']);state='succeeded';error=None;result=None
        try:
            actor=self.actor(json.loads(row['credential']));self.guard(plan,actor,True,row['id'])
            merged={};diagnostics={};integrity_queries=0
            def cancelled():
                if self.stop.is_set():return True
                lease=self.store.one('SELECT state,attempt_token FROM kp_metric_runs WHERE id=?',(row['id'],))
                if not lease or lease['state']!='running' or lease['attempt_token']!=row['attempt_token']:return True
                try:self.guard(plan,self.actor(json.loads(row['credential'])),True,row['id']);return False
                except Problem:return True
            for query in plan['queries']:
                self.guard(plan,self.actor(json.loads(row['credential'])),True,row['id'])
                if query.get('integrity_sql'):
                    check=self.warehouse.execute_governed(query['integrity_sql'],[query['spec']['table']],cancelled)
                    if cancelled():raise Problem('查询尝试已撤销或失去归属。',409)
                    integrity_queries+=1
                    if len(check)!=1 or any(int(check[0][k] or 0)!=0 for k in ['duplicate_values','missing_identity']):
                        raise Problem('整个查询窗口存在重复或缺失事实身份；未返回可能重复计款的结果。',409)
                rows=self.warehouse.execute_governed(query['sql'],[query['spec']['table']],cancelled)
                if cancelled():raise Problem('查询尝试已撤销或失去归属。',409)
                if len(rows)>plan['max_rows']:raise Problem('查询超过授权分组上限，请缩小范围。',409)
                metric=query['metric_id'];seen=set();stats={'source_rows':0,'null_values':0}
                for value in rows:
                    day=str(value['business_date']);dims=tuple(None if value['d'+str(i)] is None else str(value['d'+str(i)]) for i in range(len(plan['request']['dimension_ids'])))
                    group=(day,dims)
                    if group in seen or not plan['request']['start']<=day<=plan['request']['end']:raise Problem('引擎返回重复分组或越界日期。',502)
                    seen.add(group)
                    if any(int(value[k]) for k in ['invalid_values','duplicate_values','missing_identity']):raise Problem('发现非法金额、重复事实身份或缺失身份；结果未交付。',409)
                    number=value['value']
                    if isinstance(number,float):raise Problem('数仓返回浮点值，无法保证金额精度。',502)
                    if number is not None:
                        number=Decimal(str(number))
                        if not number.is_finite():raise Problem('数仓返回非有限值。',502)
                        number=str(number) if query['spec']['aggregation']=='sum' else int(number)
                    merged.setdefault(group,{'business_date':day,'dimensions':dict(zip(plan['request']['dimension_ids'],dims)),
                        'metrics':dict.fromkeys(plan['request']['metric_ids'])})['metrics'][metric]=number
                    for k in stats:stats[k]+=int(value[k])
                diagnostics[metric]=stats
            if len(merged)>plan['max_rows']:raise Problem('合并结果超过授权分组上限。',409)
            self.guard(plan,self.actor(json.loads(row['credential'])),True,row['id'])
            result={'rows':list(merged.values()),'diagnostics':diagnostics,'data_state':'available' if merged else 'no_data',
                'metric_semantics':{q['metric_id']:{'aggregation':q['spec']['aggregation'],
                    'additivity':'non_additive_over_groups' if q['spec']['aggregation']=='count_distinct' else 'additive_only_when_groups_partition_facts',
                    'null_policy':'preserve'} for q in plan['queries']},
                'units':{q['metric_id']:q['spec']['unit'] for q in plan['queries']},'query_count':len(plan['queries']),
                'integrity_queries':integrity_queries,
                'snapshot':plan['request']['partition'],'binding':plan['binding'],'executed':True,'published':False}
        except Exception as exc:
            state=exc.state if isinstance(exc,WarehouseError) else 'failed'
            error=str(exc) if isinstance(exc,(Problem,WarehouseError)) else '查询结果无法核验；未返回业务数据。'
        with self.store.transaction() as db:
            db.execute("UPDATE kp_metric_runs SET state=?,result=?,error=?,finished=? WHERE id=? AND state='running' AND attempt_token=?",
                (state,encoded(result) if result else None,error,time.time(),row['id'],row['attempt_token']))
        return True

    def loop(self):
        while not self.stop.is_set():
            try:
                if self.step():continue
            except Exception:pass
            self.stop.wait(.5)


def install_metric_queries(app,registry,warehouse,access,user):
    service=MetricQueries(registry,warehouse,access);app.state.metric_queries=service
    root='/api/semantic/v1/metrics'
    @app.post('/api/semantic/v1/query-tokens')
    def token(body:QueryToken,request:Request):
        actor=user(request,{'admin'});policy=body.policy.model_dump()
        plan=service.preview(MetricRequest(**{k:v for k,v in policy.items() if k not in {'max_rows','daily_runs'}}),actor)
        policy['generation']=plan['binding']['generation']
        return access.issue(actor,body.name,body.days,policy)
    @app.get(root)
    def catalog(request:Request):return service.catalog(user(request))
    @app.post(root+'/preview')
    def preview(body:MetricRequest,request:Request):return service.preview(body,user(request))
    @app.post(root+'/approvals')
    def approve_query(body:MetricApprovalRequest,request:Request):
        actor=user(request)
        return service.issue_approval(body,actor,request.cookies.get('zhoss_session'))
    @app.post(root+'/runs')
    def enqueue(body:MetricRequest,request:Request):return service.enqueue(body,user(request),request.cookies.get('zhoss_session'))
    @app.get(root+'/runs/{key}')
    def get(key:str,request:Request):return service.get(key,user(request))
    return service
