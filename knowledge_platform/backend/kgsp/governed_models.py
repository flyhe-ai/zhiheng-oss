"""Reviewed business assertions, with immutable revisions and server-bound evidence."""
import json
import re
import time
from typing import Literal
from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field
from .semantic_registry import digest, document_evidence
from .kb.service import Knowledge, Problem, audit, encoded


class Assertion(BaseModel):
    model_config=ConfigDict(extra='forbid')
    semantic_id:str=Field(pattern=r'^biz:[a-z][a-z0-9_.-]{1,100}$')
    kind:Literal['entity','property','identity','relation','lifecycle','rule','action','metric','dimension']
    name:str=Field(min_length=1,max_length=100)
    definition:dict
    evidence_ids:list[str]=Field(min_length=1,max_length=30)
    depends_on:list[str]=Field(default_factory=list,max_length=40)


class Approval(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_hash:str=Field(min_length=64,max_length=64)
    reason:str=Field(min_length=5,max_length=1000)


class GovernedModels:
    def __init__(self,registry,reference_entities=None):
        self.reference_entities=reference_entities
        self.registry,self.store=registry,registry.store
        self.k=Knowledge(self.store)
        with self.store.connect() as db:db.executescript('''
          CREATE TABLE IF NOT EXISTS kp_assertions(id TEXT PRIMARY KEY, semantic_id TEXT NOT NULL,
            content_hash TEXT UNIQUE NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL,approval TEXT,created REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS kp_assertion_heads(semantic_id TEXT PRIMARY KEY,revision_id TEXT NOT NULL);
        ''')

    def bind_evidence(self,ids,actor,semantic_id=None):
        refs=[]
        for key in sorted(set(ids)):
            if isinstance(key,str) and key.startswith('repoev:'):
                repository=getattr(self.registry,'repository_ontology',None)
                if repository is None:raise Problem('代码仓证据适配器不可用。',409)
                refs.append(repository.bind_evidence(key,actor,semantic_id))
                continue
            if key.startswith('catalogev:'):
                asset,separator,expected=key.removeprefix('catalogev:').partition(':')
                if not separator or semantic_id!='biz:'+asset or self.reference_entities is None:
                    raise Problem('来源实体证据绑定不正确。',409)
                _,_,ref=self.reference_entities.projection(asset,actor)
                if ref['evidence_id']!=key:raise Problem('来源模型版本已变化，请重新生成草稿。',409)
                refs.append(ref)
                continue
            row=self.k.evidence(key,actor,candidate=True)
            source=self.k.source(row['source_id'],actor,enabled=True)
            from .kb.connectors import current_hash
            if row['latest_revision']!=row['revision_id'] or current_hash(source,row['source_key'])!=row['content_hash']:
                raise Problem('证据原文已变化，请重新采集。',409)
            refs.append({'evidence_id':key,'object_id':row['object_id'],'revision_id':row['revision_id'],
                'source_id':row['source_id'],'source_name':source['name'],'sha256':row['content_hash'],
                'quote':row['text'],'locator':row['locator']})
        return refs

    @staticmethod
    def evidence_subject(value):
        definition=value.get('definition',{})
        return definition.get('subject') or definition.get('source') or value.get('semantic_id')

    def get(self,key,actor):
        self.registry.authorize(actor)
        row=self.store.one('''SELECT a.*, h.revision_id AS current_revision
            FROM kp_assertions a LEFT JOIN kp_assertion_heads h ON h.semantic_id=a.semantic_id
            WHERE a.id=?''',(key,))
        if not row:raise Problem('本体修订不存在。',404)
        if row['state']!='approved' and actor['role'] not in {'admin','reviewer'}:raise Problem('本体修订不存在。',404)
        value=json.loads(row['payload'])
        for ref in value['evidence']:
            if ref.get('source_type')=='catalog_entity':
                label,definition,expected=self.reference_entities.projection(ref['reference_asset_id'],actor)
                if (ref!=expected or value['semantic_id']!='biz:'+ref['reference_asset_id'] or value['name']!=label
                    or value['definition']!=definition or value['kind']!='entity' or len(value['evidence'])!=1):
                    raise Problem('本体来源投影或修订绑定已改变。',409)
            elif ref.get('source_type')=='git_sql':
                repository=getattr(self.registry,'repository_ontology',None)
                if repository is None:raise Problem('代码仓证据适配器不可用。',409)
                current=repository.bind_evidence(ref['evidence_id'],actor,self.evidence_subject(value))
                if current!=ref:raise Problem('本体代码仓证据版本已改变。',409)
            else:
                self.k.source(ref['source_id'],actor,enabled=True)
                if actor['role'] not in {'admin','reviewer'}:self.k.evidence(ref['evidence_id'],actor)
        if digest(value)!=row['content_hash']:raise Problem('本体修订摘要损坏。',409)
        return value|{'id':key,'content_hash':row['content_hash'],'state':row['state'],
            'approval':json.loads(row['approval']) if row['approval'] else None,'created':row['created'],
            'is_current_head':row['current_revision']==key}

    def validate_repository_property_binding(self,value,refs,actor):
        repository_refs=[ref for ref in refs if ref.get('source_type')=='git_sql']
        if not repository_refs:return []
        repository=getattr(self.registry,'repository_ontology',None)
        if repository is None:raise Problem('代码仓证据适配器不可用。',409)
        validated_runs=[]
        definition=value.get('definition',{})
        evidence_subject=definition.get('subject') or definition.get('source') or value.get('semantic_id')
        for ref in repository_refs:
            match=re.fullmatch(r'repoev:(repo_[a-f0-9]{32}):(obs_[a-f0-9]{64})',ref.get('evidence_id',''))
            if not match:raise Problem('代码仓属性证据编号无效。',409)
            run_id,observation_id=match.groups()
            run=self.store.one('SELECT * FROM kp_repository_ontology_runs WHERE id=?',(run_id,))
            if not run or run['state']!='candidates':raise Problem('代码仓候选运行不存在或已失效。',409)
            # Preserve generic C1 evidence use unless this observation was offered as a
            # property field; then changing the assertion kind cannot bypass C2 checks.
            result=json.loads(run['result'] or '{}')
            candidates=[item for item in result.get('items',[]) if item.get('subject_id')==evidence_subject and observation_id in item.get('evidence_ids',[])]
            property_candidates=[item for item in candidates if item.get('kind')=='property' and
                any(str(field).strip().lower() in {str(v).strip().lower() for v in [ref.get('observation',{}).get('column'),ref.get('observation',{}).get('target_column'),ref.get('observation',{}).get('output_name')]} for field in item.get('fields',[]))]
            if value['kind']!='property':
                if property_candidates:raise Problem('属性候选代码仓证据只能用于匹配字段的属性修订。',409)
                continue
            if len(repository_refs)!=1 or run['revision']!=self.current_entity_revision_id(definition.get('subject'),actor):
                raise Problem('父业务对象已变化，或属性代码仓证据不唯一。',409)
            if not property_candidates or not isinstance(definition.get('field'),str) or not isinstance(definition.get('table'),str):
                raise Problem('代码仓证据没有当前属性候选的精确字段引用。',409)
            parent=self.get(run['revision'],actor)
            parent_table=parent.get('definition',{}).get('physical_table') or parent.get('definition',{}).get('source_table')
            if parent['kind']!='entity' or parent['state']!='approved' or definition.get('subject')!=parent['semantic_id'] or definition.get('table')!=parent_table:
                raise Problem('属性主体或来源表与当前已审核业务对象不匹配。',409)
            observation=ref.get('observation',{})
            field=definition['field'].strip().lower();table=definition['table'].strip().lower()
            write_table=str(observation.get('write_table') or '').strip().lower()
            if observation.get('kind')=='column_declaration':
                exact=write_table==table and str(observation.get('column') or '').strip().lower()==field
            elif observation.get('kind')=='projection':
                exact=(write_table==table and
                    str(observation.get('target_column') or '').strip().lower()==field and
                    observation.get('target_column_binding')=='explicit_position' and
                    observation.get('resolution')!='unresolved')
            else:exact=False
            if not exact or not any(field in {str(v).strip().lower() for v in item.get('fields',[])} for item in property_candidates):
                raise Problem('代码仓观察与属性字段或物理表不精确匹配。',409)
            validated_runs.append(run_id)
        return validated_runs

    def current_entity_revision_id(self,semantic_id,actor):
        if not isinstance(semantic_id,str):return None
        head=self.store.one('SELECT revision_id FROM kp_assertion_heads WHERE semantic_id=?',(semantic_id,))
        if not head:return None
        parent=self.get(head['revision_id'],actor)
        return parent['id'] if parent['kind']=='entity' and parent['state']=='approved' else None

    def reference_draft(self,asset_id,actor):
        self.registry.authorize(actor,True)
        label,definition,ref=self.reference_entities.projection(asset_id,actor)
        body=Assertion(semantic_id='biz:'+asset_id,kind='entity',name=label,definition=definition,
                       evidence_ids=[ref['evidence_id']])
        return self.create(body,actor,reference=True)

    def create(self,body,actor,*,reference=False):
        self.registry.authorize(actor,True)
        if not reference and ('reference_asset_id' in body.definition or 'reference_model_hash' in body.definition
                              or any(key.startswith('catalogev:') for key in body.evidence_ids)):
            raise Problem('来源绑定必须由参考实体整理入口生成。',422)
        if len(encoded(body.definition))>40000:raise Problem('本体定义超出40KB。',413)
        value=body.model_dump(exclude={'evidence_ids'})
        d=value['definition'];kind=value['kind']
        required={'entity':['description','identity'],'identity':['subject','keys','scope'],
            'property':['subject','field','data_type','nullable'],'relation':['source','target','cardinality','keys','temporal'],
            'lifecycle':['subject','states','transitions'],'rule':['description','inputs','constraint'],
            'action':['subject','preconditions','inputs','outputs','execution_level'],
            'metric':['description','unit','grain','time','null_policy'],
            'dimension':['description','identity','field','data_type']}[kind]
        if any(k not in d or d[k] is None for k in required):raise Problem('本体定义缺少必要字段：'+','.join(required),400)
        if any(k in d for k in ['sql','script','command','executable']):raise Problem('本体定义不接受任意执行代码。',400)
        if kind=='entity' and (not isinstance(d['identity'],list) or not d['identity']):raise Problem('对象需明确业务身份。',400)
        def names(value,nonempty=True):
            return isinstance(value,list) and (bool(value) or not nonempty) and all(isinstance(v,str) and v.strip() for v in value) and len(set(value))==len(value)
        if kind in {'entity','dimension'} and not names(d['identity']):raise Problem('业务身份必须是非空且不重复的字段列表。',400)
        if kind=='identity' and (not names(d['keys']) or not isinstance(d['scope'],str) or not d['scope'].strip()):raise Problem('身份需明确去重键与适用范围。',400)
        if kind=='property' and (type(d['nullable']) is not bool or not all(isinstance(d[k],str) and d[k].strip() for k in ['field','data_type'])):
            raise Problem('属性需字段、类型和布尔NULL策略。',400)
        if kind=='lifecycle':
            if not names(d['states']) or not isinstance(d['transitions'],list) or not d['transitions']:raise Problem('生命周期需状态及转换列表。',400)
            for transition in d['transitions']:
                if (not isinstance(transition,dict) or not {'from','to','event'}<=set(transition)
                    or transition['from'] not in d['states'] or transition['to'] not in d['states']
                    or not isinstance(transition['event'],str) or not transition['event'].strip()):
                    raise Problem('生命周期转换需有效的起止状态及事件。',400)
        if kind=='rule' and (not names(d['inputs']) or not isinstance(d['constraint'],str) or not d['constraint'].strip()):raise Problem('规则需必要输入及约束。',400)
        if kind=='action' and (not names(d['preconditions']) or not isinstance(d['inputs'],dict) or not isinstance(d['outputs'],dict)):
            raise Problem('动作需至少一个执行前提，以及输入、输出字段定义。',400)
        if kind=='action' and any(not mapping or any(not isinstance(name,str) or not name.strip() or not isinstance(value,str) or not value.strip() for name,value in mapping.items()) for mapping in (d['inputs'],d['outputs'])):
            raise Problem('动作输入和输出各至少需要一个字段名及类型。',400)
        if kind=='entity' and d.get('instance'):
            from .business_instances import validate_instance
            validate_instance(d)
        if kind=='relation':
            if d['cardinality'] not in {'one_to_one','one_to_many','many_to_one','many_to_many'} or not isinstance(d['keys'],list) or not d['keys']:
                raise Problem('关系需明确基数和关联键。',400)
            if any(set(k)!={'source','target'} or not all(isinstance(v,str) and v for v in k.values()) for k in d['keys']):
                raise Problem('关联键格式无效。',400)
        if kind=='action' and d['execution_level'] not in {'read_only','plan_only','external_approval'}:
            raise Problem('动作执行等级不受支持。',400)
        auto=[d[k] for k in ['subject','source','target'] if k in d]
        if kind=='metric' and d.get('query'):
            from .metric_queries import validate_spec
            query=validate_spec(d['query'])
            if d['unit']!=query['unit'] or d['time']!=query['event_time'] or d['null_policy']!='preserve':
                raise Problem('指标查询的单位、时间与NULL规则必须和业务定义一致。',400)
            auto+=list(query['dimensions'])
        if kind=='rule':auto+=d['inputs'] if isinstance(d['inputs'],list) else []
        if not all(isinstance(s,str) and s.startswith('biz:') for s in auto):raise Problem('本体端点必须引用稳定业务ID。',400)
        value['depends_on']=sorted(set(body.depends_on+auto))
        if body.semantic_id in value['depends_on']:raise Problem('本体不能依赖自身。',400)
        value['evidence']=self.bind_evidence(body.evidence_ids,actor,self.evidence_subject(value))
        repository_runs=self.validate_repository_property_binding(value,value['evidence'],actor)
        value['dependency_revisions']={}
        for sid in value['depends_on']:
            head=self.store.one('SELECT revision_id FROM kp_assertion_heads WHERE semantic_id=?',(sid,))
            if not head:raise Problem('必要依赖尚未审核：'+sid,409)
            dep=self.get(head['revision_id'],actor);self.guard(dep['id'],actor)
            if body.semantic_id in self.ancestors(dep['id'],actor):raise Problem('本体依赖形成循环。',409)
            value['dependency_revisions'][sid]=dep['id']
        sha=digest(value);key='ont_'+sha[:32]
        with self.store.transaction() as db:
            for run_id in repository_runs:
                run=db.execute("SELECT revision FROM kp_repository_ontology_runs WHERE id=? AND state='candidates'",(run_id,)).fetchone()
                head=db.execute('SELECT h.revision_id,a.state,a.semantic_id FROM kp_assertion_heads h JOIN kp_assertions a ON a.id=h.revision_id WHERE h.semantic_id=?',(self.evidence_subject(value),)).fetchone()
                if not run or not head or run['revision']!=head['revision_id'] or head['state']!='approved':
                    raise Problem('父业务对象已变化，属性草稿未创建。',409)
            inserted=db.execute("INSERT OR IGNORE INTO kp_assertions VALUES (?,?,?,?, 'draft',NULL,?)",
                (key,body.semantic_id,sha,encoded(value),time.time()))
            if inserted.rowcount or not reference:
                audit(db,actor['username'],'ontology.drafted',key,{'semantic_id':body.semantic_id})
        return self.get(key,actor)

    def approve(self,key,body,actor):
        for _ in range(3):
            with self.store.connect() as db:
                # Compare data_version on this same connection. It covers all SQLite
                # inputs to the guards, including newly registered source policies.
                version=db.execute('PRAGMA data_version').fetchone()[0]
                self.registry.authorize(actor,True)
                value=self.get(key,actor)
                if value['content_hash']!=body.expected_hash or value['state'] not in {'draft','approved'}:
                    raise Problem('审核摘要或状态已改变。',409)
                self.verify_evidence_and_dependencies(value,actor)

                # File and Git reads are finished. Only a draft needs a writer;
                # an approved retry takes a read snapshot and returns its receipt.
                db.execute('BEGIN IMMEDIATE' if value['state']=='draft' else 'BEGIN')
                if db.execute('PRAGMA data_version').fetchone()[0]!=version:
                    continue
                if value['state']=='approved':
                    return value
                receipt={'actor':actor['username'],'reason':body.reason,'content_hash':body.expected_hash,'created':time.time()}
                db.execute("UPDATE kp_assertions SET state='approved',approval=? WHERE id=? AND state='draft' AND content_hash=?",
                    (encoded(receipt),key,body.expected_hash))
                db.execute('INSERT INTO kp_assertion_heads VALUES (?,?) ON CONFLICT(semantic_id) DO UPDATE SET revision_id=excluded.revision_id',
                    (value['semantic_id'],key))
                audit(db,actor['username'],'ontology.approved',key,receipt)
                return value|{'state':'approved','approval':receipt,'is_current_head':True}
        raise Problem('审核期间数据持续变化，请重新核对后重试。',409)

    def ancestors(self,key,actor):
        value=self.get(key,actor);ids=set(value['depends_on'])
        for dep in value['dependency_revisions'].values():ids|=self.ancestors(dep,actor)
        return ids

    def guard_dependencies(self,value,actor,visited=None):
        visited=set() if visited is None else visited
        if value['semantic_id'] in visited:raise Problem('本体依赖形成循环。',409)
        for sid,rid in value['dependency_revisions'].items():
            head=self.store.one('SELECT revision_id FROM kp_assertion_heads WHERE semantic_id=?',(sid,))
            if not head or head['revision_id']!=rid:raise Problem('依赖修订已经改变，需重新整理并审核。',409)
            self.guard(rid,actor,visited|{value['semantic_id']})

    def guard(self,key,actor,visited=None):
        value=self.get(key,actor)
        head=self.store.one('SELECT revision_id FROM kp_assertion_heads WHERE semantic_id=?',(value['semantic_id'],))
        if value['state']!='approved' or not head or head['revision_id']!=key:
            raise Problem('本体修订已被替代或尚未审核。',409)
        return self.verify_approved_evidence(value,actor,visited)

    def verify_approved_evidence(self,value,actor,visited=None):
        if value['state']!='approved':
            raise Problem('此修订尚未审核。',409)
        self.verify_evidence_and_dependencies(value,actor,visited)
        return value

    def verify_evidence_and_dependencies(self,value,actor,visited=None):
        # get() has just rebound every Git reference and compared its complete metadata.
        # Document refs still need the file/hash freshness check performed by bind_evidence.
        docs=document_evidence(value['evidence'])
        bound=self.bind_evidence([r['evidence_id'] for r in docs],actor,self.evidence_subject(value))
        if bound!=docs:raise Problem('本体证据版本已变化。',409)
        self.guard_dependencies(value,actor,visited)

    @staticmethod
    def release_record(value):
        record={'id':value['semantic_id'],'kind':value['kind'],'name':value['name'],
            'definition':value['definition'],'maturity':'confirmed','queryable':False,'executable':False,
            'depends_on':value['depends_on'],'evidence':value['evidence'],'document_refs':document_evidence(value['evidence']),
            'governed_revision':value['id'],'governed_hash':value['content_hash']}
        if value['kind']=='metric' and value['definition'].get('query'):record['queryable']=True
        for key in ['source','target','subject','identity']:
            if key in value['definition']:record[key]=value['definition'][key]
        return record

    def records(self,actor):
        result=[]
        for row in self.store.rows('SELECT revision_id FROM kp_assertion_heads ORDER BY semantic_id'):
            value=self.guard(row['revision_id'],actor)
            result.append(self.release_record(value))
        return result

    def list(self,actor):
        self.registry.authorize(actor)
        items=[]
        for row in self.store.rows('SELECT id FROM kp_assertions ORDER BY created DESC LIMIT 500'):
            try:items.append(self.get(row['id'],actor))
            except Problem:continue
        return {'items':items}


def install_governed_models(app,registry,user):
    from .reference_entities import ReferenceEntities
    service=GovernedModels(registry,ReferenceEntities(registry,app.state.platform.definitions));registry.governed=service;app.state.governed_models=service
    root='/api/semantic/v1/ontology'
    @app.post(root+'/reference-entities/{asset_id}/draft')
    def reference_draft(asset_id:str,request:Request):
        return service.reference_draft(asset_id,user(request,{'admin','reviewer'}))
    @app.get(root+'/revisions')
    def listing(request:Request):return service.list(user(request))
    @app.get(root+'/revisions/{key}')
    def detail(key:str,request:Request):return service.get(key,user(request))
    @app.post(root+'/revisions')
    def create(body:Assertion,request:Request):return service.create(body,user(request,{'admin','reviewer'}))
    @app.post(root+'/revisions/{key}/approve')
    def approve(key:str,body:Approval,request:Request):return service.approve(key,body,user(request,{'admin','reviewer'}))
    return service
