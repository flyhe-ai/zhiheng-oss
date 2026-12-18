"""Immutable semantic releases. SQLite owns activation; source evidence owns validity."""
from __future__ import annotations
import hashlib
import json
import time
from pathlib import Path

from .ontology import read_model
from .kb.connectors import current_hash
from .kb.service import Knowledge, Problem, audit, encoded

CONTRACT='zhiheng-semantic-v1'
EXCLUDED='dwd_ec.dwd_trade_df_order_detail'


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def document_evidence(refs):
    # Early release snapshots also stored repository evidence under document_refs.
    return [ref for ref in refs if ref.get('source_type') not in {'git_sql','catalog_entity'}]


class SemanticRegistry:
    def __init__(self,store,ecommerce,candidates,projector=None):
        self.store,self.ec,self.candidates,self.projector=store,ecommerce,candidates,projector
        with store.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS kp_semantic_releases(
              id TEXT PRIMARY KEY, content_hash TEXT UNIQUE NOT NULL, payload TEXT NOT NULL,
              state TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL,
              approval TEXT, projection TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS kp_semantic_active(
              singleton INTEGER PRIMARY KEY CHECK(singleton=1), release_id TEXT,
              generation INTEGER NOT NULL DEFAULT 0, projection_id INTEGER, digest TEXT);
            INSERT OR IGNORE INTO kp_semantic_active(singleton,generation) VALUES(1,0);
            ''')
            db.execute("UPDATE kp_semantic_releases SET state='outcome_unknown',error='投影期间服务中断，请核对远端状态后恢复。' WHERE state='projecting'")

    def authorize(self,actor,write=False):
        from .kb.auth import principal
        current=self.store.one('SELECT * FROM users WHERE id=?',(actor['id'],))
        if not current:raise Problem('身份已失效。',401)
        actor.update(principal(current))
        if actor.get('credential_kind')=='integration':
            token=self.store.one('SELECT expires,revoked,scopes,policy FROM kp_semantic_tokens WHERE id=?',(actor['token_id'],))
            if not token or token['revoked'] or token['expires']<=time.time():raise Problem('集成认证已失效。',401)
            actor['scopes']=json.loads(token['scopes']);actor['policy']=json.loads(token['policy']) if token['policy'] else None
        self.ec.authorize(actor)
        if write and (actor['role'] not in {'admin','reviewer'} or actor.get('credential_kind')=='integration'):
            raise Problem('仅审核人会话可管理语义发布。',403)

    def status(self,actor):
        self.authorize(actor)
        active=dict(self.store.one('SELECT * FROM kp_semantic_active WHERE singleton=1'))
        return {'contract':CONTRACT,'active_release':active['release_id'],'generation':active['generation'],
                'projection_id':active['projection_id'],'scope':'本机电商语义；参考定义与可执行指标分开',
                'business_instances':False,'external_network':'localhost_only'}

    def _row(self,key):
        row=self.store.one('SELECT * FROM kp_semantic_releases WHERE id=?',(key,))
        if not row:raise Problem('语义发布不存在。',404)
        return dict(row)

    def _payload(self,row):
        payload=json.loads(row['payload'])
        if digest(payload)!=row['content_hash']:raise Problem('语义发布内容摘要不一致。',409)
        return payload

    def _source_guard(self,payload):
        for path,expected in payload['source_manifest'].items():
            try:valid=hashlib.sha256(Path(path).read_bytes()).hexdigest()==expected
            except OSError:valid=False
            if not valid:raise Problem('语义来源已改变或不可读，请重新准备并发布；未回退旧版本。',409)

    def _document_guard(self,refs,actor):
        knowledge=Knowledge(self.store)
        for ref in refs:
            source=knowledge.source(ref['source_id'],actor,enabled=True)
            obj=self.store.one('SELECT * FROM objects WHERE id=?',(ref['object_id'],))
            rev=self.store.one('SELECT * FROM revisions WHERE id=?',(ref['revision_id'],))
            if not obj or obj['deleted'] or obj['latest_revision']!=ref['revision_id'] or not rev or rev['state'] not in {'pending','published'}:
                raise Problem('发布引用的文档修订已失效。',409)
            if current_hash(source,obj['source_key'])!=ref['sha256']:
                raise Problem('发布引用的原文已改变。',409)

    def guard_governed_record(self,record,actor):
        current=self.governed.guard(record['governed_revision'],actor)
        if current['content_hash']!=record['governed_hash'] or current['evidence']!=record['evidence']:
            raise Problem('本体依据已改变。',409)

    def visible_records(self,payload,actor):
        self.authorize(actor);self._source_guard(payload)
        result=[]
        lookup={r['id']:r for r in payload['records']}
        # Match release paths to registered roots once per request, not once per evidence item.
        policy_sql='SELECT id,kind,root,enabled,groups_json FROM sources ORDER BY id'
        sources=self.store.rows(policy_sql)
        path_sources={}
        for record in payload['records']:
            try:
                self._document_guard(document_evidence(record.get('document_refs',[])),actor)
                for ref in record['evidence']:
                    if not ref.get('path') or ref.get('source_type')=='git_sql':continue
                    path=(self.ec.root/ref['path']).resolve()
                    if path not in path_sources:
                        path_sources[path]=[src['id'] for src in sources
                            if path==Path(src['root']) or src['kind']=='directory' and path.is_relative_to(src['root'])]
                    for source_id in path_sources[path]:
                        Knowledge(self.store).source(source_id,actor,enabled=True)
                if record.get('candidate_id'):
                    current=self.store.one('SELECT state,content_hash FROM ontology_candidates WHERE id=?',(record['candidate_id'],))
                    if not current or current['state']!='approved' or current['content_hash']!=record['candidate_hash']:
                        raise Problem('发布候选的审核依据已失效。',409)
                if record.get('governed_revision'):
                    self.guard_governed_record(record,actor)
                if record.get('development_package'):self.development.guard_record(record)
                if any(k not in lookup or digest(lookup[k])!=sha for k,sha in record.get('dependency_hashes',{}).items()):
                    raise Problem('必要依赖定义的内容已变化。',409)
            except Problem:continue
            result.append(record)
        visible={r['id'] for r in result}
        # Remove derived facts whenever a necessary endpoint/dependency is hidden.
        while True:
            reduced=[r for r in result if set(r.get('depends_on',[]))<=visible]
            if len(reduced)==len(result):break
            result=reduced;visible={r['id'] for r in result}
        if sources!=self.store.rows(policy_sql):
            raise Problem('读取期间来源配置发生变化，请刷新后重试。',409)
        return result

    def live_revisions(self,actor):
        status=self.status(actor)
        key=status['active_release']
        visible=[]
        if key:
            payload=self._payload(self._row(key))
            # A governed revision may rely on records outside the governance catalog.
            # Use the consumer's full visibility and dependency checks before filtering.
            visible=self.visible_records(payload,actor)
        current=self.status(actor)
        if (current['active_release'],current['generation'])!=(key,status['generation']):
            raise Problem('读取期间生效版本已切换，请刷新后重试。',409)
        entity_ids={r['id'] for r in visible if r.get('governed_revision') and r['kind']=='entity'}
        items=[]
        for record in visible:
            if not record.get('governed_revision'):
                continue
            item={'semantic_id':record['id'],'revision_id':record['governed_revision'],
                  'content_hash':record['governed_hash'],'kind':record['kind'],'name':record['name']}
            definition=record['definition']
            if record['kind']=='relation':
                source, target = definition.get('source'), definition.get('target')
                if source in entity_ids and target in entity_ids:
                    item['relation_endpoints'] = {'source':source, 'target':target}
            if record['kind'] in {'property', 'identity', 'lifecycle', 'action', 'rule'}:
                refs = definition.get('inputs', []) if record['kind'] == 'rule' else [definition.get('subject')]
                entity_refs = list(dict.fromkeys(ref for ref in refs if isinstance(ref, str) and ref in entity_ids))
                if entity_refs:
                    item['entity_refs'] = entity_refs
            if any(ref.get('source_type')=='catalog_entity' for ref in record['evidence']):
                item['reference_asset_id']=definition['reference_asset_id']
                item['reference_model_hash']=definition['reference_model_hash']
            terms=[definition.get(field) for field in ('physical_table','source_table','table')]
            aliases=definition.get('aliases')
            if isinstance(aliases,list):
                terms.extend(aliases)
            search_terms=list(dict.fromkeys(term.strip() for term in terms if isinstance(term,str) and term.strip()))
            if search_terms:
                item['search_terms']=search_terms
            items.append(item)
        return {'active_release':key,'generation':status['generation'],'items':items}

    def detail(self,key,actor):
        self.authorize(actor);row=self._row(key);payload=self._payload(row)
        records=self.visible_records(payload,actor)
        projection=json.loads(row['projection']) if row['projection'] else None
        return {k:row[k] for k in ['id','content_hash','state','reason','created','error']}|{
            'published':self.status(actor)['active_release']==key,'records':records,'record_count':len(records),
            'projection':projection,'approval':json.loads(row['approval']) if row['approval'] else None,
            'contract':CONTRACT,'filtered_by_access':len(records)!=len(payload['records'])}

    def releases(self,actor):
        self.authorize(actor)
        return {'items':[{'id':r['id'],'content_hash':r['content_hash'],'state':r['state'],'created':r['created'],
                         'reason':r['reason']} for r in self.store.rows('SELECT * FROM kp_semantic_releases ORDER BY created DESC LIMIT 100')]}

    def prepare(self,actor,reason):
        self.authorize(actor,True)
        model=read_model(self.ec.root);catalog=self.ec.catalog(actor)
        manifest={str((self.ec.root/p).resolve()):h for p,h in (model['source_manifest']|catalog['source_manifest']).items()}
        metric_lookup={m['id']:m for m in catalog['items']}
        records=[]
        for item in model['fine_catalog']:
            metric=metric_lookup.get(item['id'])
            refs=item['evidence']
            mapping=item.get('physical')
            record={'id':item['id'],'kind':item['asset_type'],'name':item['label'],
                    'definition':item.get('business_definition') or item['definition'],
                    'identity':item.get('identity'),'mapping':mapping,'maturity':'reference',
                    'evidence':refs,'depends_on':[],'queryable':False}
            if mapping and mapping.get('table')==EXCLUDED:
                record['mapping_status']='excluded_source'
            if metric:
                record.update(definition=metric['definition'],metric=metric,evidence=metric['evidence'],
                    queryable=metric['id']=='ec_gmv' and metric['business_status']=='approved' and metric['can_trial'],
                    maturity='confirmed' if metric['business_status']=='approved' else 'needs_evidence')
                if metric['id']=='ec_gmv' and record['queryable']:
                    from .metric_queries import gmv_contract
                    record['query_contract']=gmv_contract()
                    record['query_limitations']=['维度仅按来源tenant_id/first_category_id原始字段分组；未证明跨系统类目归一或维表映射。',
                        '沿用原始GMV口径，不增加有效订单/支付过滤；事实粒度与来源行数需随结果核对。']
                if metric['source_sql']:
                    path=demo_source(metric['source_sql'])
                    if path.is_file():
                        sha=hashlib.sha256(path.read_bytes()).hexdigest();manifest[str(path.resolve())]=sha
                        record['evidence']=[*record['evidence'],{'path':str(path.resolve()),'locator':metric['table']+'.'+metric['measure'],'sha256':sha}]
            records.append(record)
            for prop in item.get('properties',[]):
                records.append({'id':item['id']+'.'+prop['id'],'kind':'property','name':prop.get('label') or prop['id'],
                    'definition':prop,'subject':item['id'],'depends_on':[item['id']],'maturity':'reference',
                    'evidence':prop.get('evidence') or refs,'queryable':False})
        for key,metric in metric_lookup.items():
            if key not in {r['id'] for r in records}:
                records.append({'id':key,'kind':'metric','name':metric['label'],'definition':metric['definition'],
                    'metric':metric,'maturity':'needs_evidence','queryable':False,'evidence':metric['evidence'],
                    'depends_on':[]})
        ids={r['id'] for r in records}
        for link in model['fine_relations']:
            if link['source'] in ids and link['target'] in ids:
                records.append({'id':'relation:'+link['id'],'kind':'relation','name':link['label'],
                    'definition':link,'source':link['source'],'target':link['target'],
                    'depends_on':[link['source'],link['target']],'maturity':'reference',
                    'evidence':link['evidence'],'queryable':False})
        for action in model['actions']:
            records.append({'id':'action:'+action['id'],'kind':'action','name':action['label'],
                'definition':action,'maturity':'reference','evidence':action['evidence'],'depends_on':[],
                'queryable':False,'executable':False})
        # Approved imported suggestions remain reference unless their sources are server-bound.
        for item in self.candidates.list(actor)['items']:
            if item['state']!='approved':continue
            evidence=item['evidence'];p=item['payload'];refs=evidence.get('refs',[])
            if item['kind'].startswith('doc_'):
                if item.get('evidence_status')!='current':continue
                self._document_guard(refs,actor)
            records.append({'id':'candidate:'+item['id'],'kind':item['kind'].removeprefix('doc_'),
                'name':p.get('name',p.get('label',item['semantic_id'])),'definition':p,
                'maturity':'reference','queryable':False,'executable':False,
                'evidence':refs or [evidence],'document_refs':refs,'depends_on':[],
                'candidate_hash':item['content_hash'],'candidate_id':item['id'],
                'source_binding':'document_revision' if refs else 'unverified_import'})
        if getattr(self,'governed',None):records.extend(self.governed.records(actor))
        if getattr(self,'development',None):records.extend(self.development.records(actor,records))
        if len({r['id'] for r in records})!=len(records):raise Problem('语义身份重复，不能准备发布。',409)
        payload={'contract':CONTRACT,'records':sorted(records,key=lambda r:r['id']),
            'source_manifest':manifest,'groups':['team'],'excluded_tables':[EXCLUDED],
            'execution_policy':'server_compiled_confirmed_metrics_only','business_instances':False}
        from knowledge_platform.integrations.openspg_warehouse.model import parse_ddl
        gmv=metric_lookup['ec_gmv'];ddl_path=demo_source(gmv['source_sql'])
        ddl,_=parse_ddl(ddl_path.read_text(encoding='utf8'))
        table=next((t for t in ddl if t['table']==gmv['table']),None)
        required={'order_amt','order_time','order_create_type','data_dt'}
        columns=[c for c in table['columns'] if c['name'] in required] if table else []
        if {c['name'] for c in columns}!=required:raise Problem('GMV 交换所需字段没有完整来源依据。',409)
        if table and not {'tenant_id','first_category_id'}<={c['name'] for c in table['columns']}:
            raise Problem('GMV来源字段分组缺少源码依据。',409)
        payload['interchange_columns']=columns
        return self._save_draft(payload,actor,reason)

    def _save_draft(self,payload,actor,reason,entity_scope=None):
        content_hash=digest(payload);key='sem_'+content_hash[:32]
        with self.store.transaction() as db:
            if entity_scope:
                self._check_entity_scope(db,entity_scope)
            db.execute('INSERT OR IGNORE INTO kp_semantic_releases VALUES (?,?,?,?,?,?,?,NULL,NULL,NULL)',
                (key,content_hash,encoded(payload),'draft',actor['username'],reason,time.time()))
            audit(db,actor['username'],'semantic.prepared',key,{'content_hash':content_hash,**(entity_scope or {})})
        return {k:v for k,v in self.detail(key,actor).items() if k!='records'}

    @staticmethod
    def _check_entity_scope(db,scope):
        active=db.execute('SELECT release_id,generation FROM kp_semantic_active WHERE singleton=1').fetchone()
        if (active['release_id'],active['generation'])!=(scope['base_release'],scope['generation']):
            raise Problem('当前生效版本已切换，请重新准备单条清单。',409)
        head=db.execute('SELECT revision_id FROM kp_assertion_heads WHERE semantic_id=?',(scope['semantic_id'],)).fetchone()
        if not head or head['revision_id']!=scope.get('head_revision',scope['revision_id']):
            raise Problem('已审核修订已变化，请重新核对。',409)

    def _pinned_item(self,record,actor):
        # A replaced approval can still be pinned in the immutable active version.
        # Only the release manager can inspect it here, after all evidence is rebound.
        if not record.get('governed_revision'):
            raise Problem('该标识已由其他来源的定义占用。',409)
        value=self.governed.get(record['governed_revision'],actor)
        try:
            self.governed.verify_approved_evidence(value,actor)
        except Problem as exc:
            if '依赖修订已经改变' in str(exc):
                raise Problem('原清单引用的依赖修订已被替代。请在修订与审核中对照依赖链，整理受影响修订后整版审核发布。',409) from exc
            raise
        if self.governed.release_record(value)!=record:
            raise Problem('生效清单与已审核修订不匹配。',409)
        return value

    def item_release_state(self,actor,revision_id):
        self.authorize(actor,True)
        selected=self.governed.get(revision_id,actor)
        status=self.status(actor)
        pinned=None
        if status['active_release']:
            base=self._payload(self._row(status['active_release']))
            self._source_guard(base)
            record=next((r for r in base['records'] if r['id']==selected['semantic_id']),None)
            if record:
                pinned=self._pinned_item(record,actor)['id']
        return {'active_release':status['active_release'],'generation':status['generation'],
                'pinned_revision':pinned,'is_current_head':selected['is_current_head']}

    def _entity_change(self,actor,revision_id,operation,generation,*,all_kinds=False):
        self.authorize(actor,True)
        status=self.status(actor)
        if not status['active_release'] or status['generation']!=generation:
            raise Problem('缺少有效生效基线或激活代数已变化，请刷新。',409)
        base=self._payload(self._row(status['active_release']))
        value=self.governed.get(revision_id,actor)
        if not all_kinds and value['kind']!='entity':
            raise Problem('仅能选择已审核的业务对象修订。',422)
        sid=value['semantic_id']
        records={r['id']:r for r in base['records']}
        if len(records)!=len(base['records']):
            raise Problem('基线存在重复语义 ID，无法单独切换。',409)
        prev=records.get(sid)
        pinned=self._pinned_item(prev,actor) if prev else None
        visible={r['id'] for r in self.visible_records(base,actor)}
        # Only a superseded target with freshly validated evidence may be hidden.
        missing=set(records)-visible
        if missing and not (all_kinds and missing=={sid} and pinned and not pinned['is_current_head']):
            raise Problem('其他生效定义存在不可见或已失效的依据。请先核查来源权限；若多个治理项的依赖修订已被替代，请整理受影响修订后整版审核发布。',409)
        if operation in {'offline','update'} and any(
                sid in r.get('depends_on',[]) or sid in r.get('dependency_hashes',{}) for r in base['records']):
            raise Problem('其他生效定义依赖此项；请先处理依赖项。',409)
        if operation=='offline':
            if not pinned or pinned['id']!=revision_id:
                raise Problem('当前版本未收录所选修订。',409)
            del records[sid]
        elif operation in {'online','update'}:
            self.governed.guard(revision_id,actor)
            if operation=='online' and prev:
                raise Problem('当前版本已收录该标识，请核对更新操作。',409)
            if operation=='update' and (not all_kinds or not pinned or pinned['id']==revision_id or pinned['kind']!=value['kind']):
                raise Problem('更新需要同类型、同标识的另一条已上线修订。',409)
            if any(records.get(dep,{}).get('governed_revision')!=rid for dep,rid in value['dependency_revisions'].items()):
                raise Problem('依赖的已审核修订尚未上线，请先发布依赖项。',409)
            records[sid]=self.governed.release_record(value)
        else:
            raise Problem('未知的发布操作。',422)
        head=self.store.one('SELECT revision_id FROM kp_assertion_heads WHERE semantic_id=?',(sid,))
        target={**base,'records':sorted(records.values(),key=lambda r:r['id'])}
        scope={'base_release':status['active_release'],'generation':generation,'semantic_id':sid,
               'revision_id':revision_id,'head_revision':head['revision_id'] if operation=='offline' and head else revision_id,
               'operation':operation}
        return target,scope,prev if missing else None

    def prepare_entity(self,actor,revision_id,operation,generation,reason,*,all_kinds=False):
        target,scope,previous=self._entity_change(actor,revision_id,operation,generation,all_kinds=all_kinds)
        result=self._save_draft(target,actor,reason,scope)
        if previous:
            self.authorize(actor,True)
            self._pinned_item(previous,actor)
            result['superseded_record']={k:previous[k] for k in ('id','kind','governed_revision','governed_hash')}
        return result

    def activate_entity(self,key,actor,revision_id,operation,generation,expected_hash,reason,*,all_kinds=False):
        target,scope,_=self._entity_change(actor,revision_id,operation,generation,all_kinds=all_kinds)
        if digest(target)!=expected_hash:
            raise Problem('所选清单与单条变更不一致。',409)
        return self.activate(key,actor,expected_hash,generation,reason,entity_scope=scope)

    def active(self,actor,release_id=None):
        status=self.status(actor)
        key=release_id or status['active_release']
        if not key or key!=status['active_release']:raise Problem('没有可用的当前语义发布，请先完成审核、投影和激活。',409)
        row=self._row(key);payload=self._payload(row)
        return row,payload,self.visible_records(payload,actor),status

    def approve(self,key,actor,expected_hash,reason):
        self.authorize(actor,True);row=self._row(key);payload=self._payload(row)
        if expected_hash!=row['content_hash'] or row['state'] not in {'draft','approved'}:
            raise Problem('发布摘要或状态已变化，请刷新核对。',409)
        if len(self.visible_records(payload,actor))!=len(payload['records']):
            raise Problem('发布包含失效或无权审核的证据，不能批准。',409)
        approval={'actor':actor['username'],'content_hash':expected_hash,'reason':reason,'created':time.time(),
                  'scope':'确认发布清单与参考成熟度；不提升参考事实或授权生产执行'}
        with self.store.transaction() as db:
            changed=db.execute("UPDATE kp_semantic_releases SET state='approved',approval=? WHERE id=? AND content_hash=? AND state IN ('draft','approved')",
                               (encoded(approval),key,expected_hash))
            if changed.rowcount!=1:raise Problem('发布已被其他请求处理。',409)
            audit(db,actor['username'],'semantic.approved',key,{'content_hash':expected_hash})
        return {k:v for k,v in self.detail(key,actor).items() if k!='records'}

    def project(self,key,actor,expected_hash):
        self.authorize(actor,True);row=self._row(key);payload=self._payload(row)
        if expected_hash!=row['content_hash'] or row['state'] not in {'approved','projection_failed','outcome_unknown','projected'}:
            raise Problem('仅已审核且未激活的版本可显式投影。',409)
        if not row['approval'] or json.loads(row['approval'])['content_hash']!=expected_hash:
            raise Problem('审批摘要无效。',409)
        if len(self.visible_records(payload,actor))!=len(payload['records']):raise Problem('发布依赖不可用，不能投影。',409)
        with self.store.transaction() as db:
            changed=db.execute("UPDATE kp_semantic_releases SET state='projecting',error=NULL WHERE id=? AND state IN ('approved','projection_failed','outcome_unknown','projected')",(key,))
            if changed.rowcount!=1:raise Problem('投影已被其他请求认领。',409)
        try:
            from .semantic_exchange import export_release
            exchange=export_release(payload,self.store.home)
            projection=self.projector.project(payload,expected_hash)
            if len(self.visible_records(payload,actor))!=len(payload['records']):raise Problem('投影期间来源或权限变化，禁止激活。',409)
            projection['exchange']=exchange
            state='projected';error=None
        except Problem as exc:
            projection=None;state='outcome_unknown' if exc.status==503 else 'projection_failed';error=str(exc)
        except Exception:
            projection=None;state='outcome_unknown';error='投影未确认完成，未激活；请核对后显式恢复。'
        with self.store.transaction() as db:
            db.execute('UPDATE kp_semantic_releases SET state=?,projection=?,error=? WHERE id=?',
                       (state,encoded(projection) if projection else None,error,key))
            audit(db,actor['username'],'semantic.projected' if state=='projected' else 'semantic.projection_failed',key,{'state':state})
        return {k:v for k,v in self.detail(key,actor).items() if k!='records'}

    def activate(self,key,actor,expected_hash,generation,reason,*,entity_scope=None):
        self.authorize(actor,True);row=self._row(key);payload=self._payload(row)
        if expected_hash!=row['content_hash'] or row['state'] not in {'projected','active','superseded'} or not row['projection']:
            raise Problem('必须完成同一摘要的审批、交换与投影回读。',409)
        if len(self.visible_records(payload,actor))!=len(payload['records']):raise Problem('发布依赖不可用，禁止激活或回滚。',409)
        projection=json.loads(row['projection'])
        if not projection.get('verified') or projection['content_hash']!=expected_hash or projection['exchange']['critical_losses']:
            raise Problem('投影或交换验证失效。',409)
        self.projector.verify(payload,projection)
        from .semantic_exchange import verify_files
        verify_files(projection['exchange'],self.store.home)
        # The selected tuple is authoritative for every consumer; rollback uses
        # the same CAS and increments the generation to prevent ABA overwrites.
        with self.store.transaction() as db:
            old=db.execute('SELECT * FROM kp_semantic_active WHERE singleton=1').fetchone()
            if old['generation']!=generation:raise Problem('当前激活代数已改变，请刷新后重试。',409)
            self.authorize(actor,True)
            if entity_scope:
                self._check_entity_scope(db,entity_scope)
                if entity_scope['operation'] in {'offline','update'}:
                    old_payload=self._payload(self._row(entity_scope['base_release']))
                    old_item=next(r for r in old_payload['records'] if r['id']==entity_scope['semantic_id'])
                    self._pinned_item(old_item,actor)
            if len(self.visible_records(payload,actor))!=len(payload['records']):
                raise Problem('投影回读期间权限或依赖已变化，未切换版本。',409)
            self._source_guard(payload)
            if old['release_id'] and old['release_id']!=key:
                db.execute("UPDATE kp_semantic_releases SET state='superseded' WHERE id=?",(old['release_id'],))
            db.execute('UPDATE kp_semantic_active SET release_id=?,generation=generation+1,projection_id=?,digest=? WHERE singleton=1',
                       (key,projection['project_id'],expected_hash))
            db.execute("UPDATE kp_semantic_releases SET state='active' WHERE id=?",(key,))
            audit(db,actor['username'],'semantic.activated',key,{**(entity_scope or {}),'generation':generation+1,'reason':reason,'previous':old['release_id']})
        return self.status(actor)

    def graph(self,actor,search='',kind='',page=1,page_size=20):
        row,payload,records,state=self.active(actor)
        receipt=json.loads(row['projection'])
        self.projector.verify(payload,receipt)
        # Return only the caller's accessible records after proving the remote
        # projection matches them; no full-graph or hidden-node counts leak.
        records=self.visible_records(payload,actor)
        matched=[r for r in records if (not kind or r['kind']==kind) and search.casefold() in (r['name']+' '+r['id']).casefold()]
        start=(page-1)*page_size;items=matched[start:start+page_size]
        selected={r['id'] for r in items}
        relationships=[r for r in records if r['kind']=='relation' and (r.get('source') in selected or r.get('target') in selected)][:30]
        endpoints={d for r in relationships for d in r.get('depends_on',[])}
        neighbors=[r for r in records if r['id'] in endpoints and r['id'] not in selected][:40]
        return {'release_id':row['id'],'generation':state['generation'],'origin':'openspg_verified_projection',
            'project_id':receipt['project_id'],'namespace':receipt['namespace'],'items':items,
            'relationships':relationships,'neighbors':neighbors,'total':len(matched),'page':page,'page_size':page_size,
            'business_instances':False,'notice':'业务类型、属性与参考关系；不是订单业务实例。'}


def demo_source(name):
    from pathlib import Path
    from .kb.service import Problem
    root = Path(__file__).resolve().parents[3] / 'examples/demo/sql'
    path = (root / name).resolve()
    if path.parent != root or path.name != 'ec_gmv.sql' or not path.is_file():
        raise Problem('缺少已登记的演示 SQL 文件。', 409)
    return path
