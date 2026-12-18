"""Explicit-identity business lookups and isolated instance projections."""
import json
import time
from datetime import date
from fastapi import Request
from pydantic import BaseModel,ConfigDict,Field
from .metric_queries import field,literal
from .source_connectors import TABLE,EXCLUDED
from .semantic_registry import digest
from .kb.service import Problem,encoded,uid
from .warehouse import WarehouseError


def validate_instance(definition):
    spec=definition.get('instance')
    if not isinstance(spec,dict) or set(spec)!={'table','partition','fields'}:raise Problem('实例映射需表、分区与显式属性清单。',400)
    if not isinstance(spec['table'],str) or not re_table(spec['table']):raise Problem('实例只允许已审核的电商DWD/DWS表。',400)
    field(spec['partition'])
    if not isinstance(spec['fields'],dict) or not 1<=len(spec['fields'])<=40:raise Problem('实例属性需显式选择1–40字段。',400)
    keys=definition['identity']
    if not isinstance(keys,list) or not keys or not set(keys)<=set(spec['fields']):raise Problem('实例属性必须包含完整业务身份。',400)
    for key,value in spec['fields'].items():
        field(key)
        if not isinstance(value,dict) or set(value)!={'label','masked'} or type(value['masked']) is not bool or not isinstance(value['label'],str):raise Problem('实例属性需名称及脱敏策略。',400)
    return spec


def re_table(table):return TABLE.fullmatch(table) and table!=EXCLUDED and table.startswith(('dwd_ec.','dws_ec.'))


class InstanceRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    entity_id:str=Field(max_length=100)
    identity:dict[str,str]
    partition:str=Field(max_length=10)
    release_id:str=Field(max_length=80)
    idempotency_key:str=Field(min_length=8,max_length=100)


class BusinessInstances:
    def __init__(self,registry,warehouse):
        self.registry,self.store,self.warehouse=registry,registry.store,warehouse
        with self.store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_business_instances(id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,
                request_hash TEXT NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL,projection TEXT,projection_state TEXT,
                created REAL NOT NULL,idempotency_key TEXT NOT NULL,UNIQUE(actor_id,idempotency_key))''')
            db.execute("UPDATE kp_business_instances SET state='outcome_unknown' WHERE state='running'")
            db.execute("UPDATE kp_business_instances SET projection_state='outcome_unknown' WHERE projection_state='running'")

    def guard(self,value,actor):
        row,_,records,status=self.registry.active(actor,value['binding']['release_id'])
        if status['generation']!=value['binding']['generation']:raise Problem('实例依赖的激活代数已改变。',409)
        entity=next((r for r in records if r['id']==value['entity_id']),None)
        if not entity or digest(entity)!=value['binding']['entity_hash']:raise Problem('实例依赖的对象或证据已失效。',409)
        return entity,records

    def get(self,key,actor):
        self.registry.authorize(actor,True)
        row=self.store.one('SELECT * FROM kp_business_instances WHERE id=? AND actor_id=?',(key,actor['id']))
        if not row:raise Problem('业务实例回执不存在。',404)
        value=json.loads(row['payload']);self.guard(value,actor)
        return value|{'id':key,'state':row['state'],'projection':json.loads(row['projection']) if row['projection'] else None,'projection_state':row['projection_state']}

    def lookup(self,body,actor):
        self.registry.authorize(actor,True)
        row,_,records,status=self.registry.active(actor,body.release_id)
        entity=next((r for r in records if r['id']==body.entity_id and r['kind']=='entity' and r['maturity']=='confirmed' and r.get('governed_revision')),None)
        if not entity:raise Problem('对象尚无已审核的实例映射。',409)
        spec=validate_instance(entity['definition']);keys=entity['definition']['identity']
        if set(body.identity)!=set(keys) or any(not v.strip() for v in body.identity.values()):raise Problem('必须提供完整且非空的业务身份，含租户键。',400)
        try:
            date.fromisoformat(body.partition)
            if len(body.partition)!=10:raise ValueError()
        except ValueError:raise Problem('快照需标准日期。',400) from None
        request_hash=digest(body.model_dump(exclude={'idempotency_key'}))
        old=self.store.one('SELECT id,request_hash FROM kp_business_instances WHERE actor_id=? AND idempotency_key=?',(actor['id'],body.idempotency_key))
        if old:
            if old['request_hash']!=request_hash:raise Problem('实例查询幂等键范围已改变。',409)
            return self.get(old['id'],actor)
        sql='SELECT '+('\n     ,'.join(spec['fields']))+'\nFROM '+spec['table']+'\nWHERE '+spec['partition']+' = '+literal(body.partition)
        sql+=''.join('\n  AND '+field(k)+' = '+literal(body.identity[k]) for k in keys)+'\nLIMIT 2'
        value={'entity_id':body.entity_id,'identity':body.identity,'partition':body.partition,'business_instance':True,
            'binding':{'release_id':row['id'],'generation':status['generation'],'entity_hash':digest(entity)},
            'sql':sql,'values':None,'created':time.time(),'projection':None,'evidence':entity['evidence']}
        key='inst_'+uid()
        with self.store.transaction() as db:db.execute("INSERT INTO kp_business_instances VALUES (?,?,?,?,'running',NULL,NULL,?,?)",(key,actor['id'],request_hash,encoded(value),value['created'],body.idempotency_key))
        try:
            rows=self.warehouse.execute_governed(sql,[spec['table']],lambda:False)
            self.guard(value,actor)
            if len(rows)>1:raise Problem('实例身份匹配多条事实，不能展示歧义对象。',409)
            state='succeeded' if rows else 'not_found'
            if rows:value['values']={k:'***' if spec['fields'][k]['masked'] else None if rows[0][k] is None else str(rows[0][k]) for k in spec['fields']}
        except Exception as exc:
            state=exc.state if isinstance(exc,WarehouseError) else 'failed'
            value['error']=str(exc) if isinstance(exc,(Problem,WarehouseError)) else '业务实例读取未确认成功。'
        with self.store.transaction() as db:db.execute("UPDATE kp_business_instances SET state=?,payload=? WHERE id=? AND state='running'",(state,encoded(value),key))
        return self.get(key,actor)

    def project(self,key,actor):
        self.registry.authorize(actor,True);value=self.get(key,actor)
        if value['state']!='succeeded':raise Problem('只有已核验的实例可生成隔离投影。',409)
        entity,records=self.guard(value,actor)
        if value['projection_state']=='verified':return value
        with self.store.transaction() as db:
            changed=db.execute("UPDATE kp_business_instances SET projection_state='running' WHERE id=? AND (projection_state IS NULL OR projection_state IN ('failed','outcome_unknown'))",(key,))
            if changed.rowcount!=1:raise Problem('实例投影已经运行。',409)
        lookup={r['id']:r for r in records};chosen={entity['id']}
        while True:
            more={d for sid in chosen for d in lookup[sid].get('depends_on',[])}
            if more<=chosen:break
            chosen|=more
        model=[lookup[sid] for sid in sorted(chosen)]
        instance={'id':key,'kind':'business_instance','name':entity['name']+' · 指定身份',
            'definition':{'values':value['values'],'partition':value['partition'],'binding':value['binding']},
            'maturity':'observed','queryable':False,'depends_on':[entity['id']],'evidence':value['evidence']}
        payload={'contract':'zhiheng-instance-projection-v1','records':[*model,instance],'business_instances':True,'type_release':value['binding']}
        try:
            projection=self.registry.projector.project(payload,digest(payload));self.guard(value,actor)
            state='verified'
        except Problem:
            projection=None;state='outcome_unknown'
        with self.store.transaction() as db:db.execute("UPDATE kp_business_instances SET projection=?,projection_state=? WHERE id=? AND projection_state='running'",(encoded(projection) if projection else None,state,key))
        return self.get(key,actor)


def install_instances(app,registry,warehouse,user):
    service=BusinessInstances(registry,warehouse);app.state.business_instances=service
    root='/api/semantic/v1/instances'
    @app.post(root)
    def lookup(body:InstanceRequest,request:Request):return service.lookup(body,user(request,{'admin','reviewer'}))
    @app.get(root+'/{key}')
    def get(key:str,request:Request):return service.get(key,user(request,{'admin','reviewer'}))
    @app.post(root+'/{key}/project')
    def project(key:str,request:Request):return service.project(key,user(request,{'admin','reviewer'}))
    return service
