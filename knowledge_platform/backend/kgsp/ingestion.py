"""Continuous collection: immutable snapshots, access checks, and governed knowledge intake."""
from __future__ import annotations
import difflib
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from .kb.auth import can_read, principal
from .kb.connectors import snapshot, Item
from .kb.service import Knowledge, Problem, audit, encoded, uid


def sha(value):
    return hashlib.sha256(value if isinstance(value,bytes) else encoded(value).encode()).hexdigest()


class Ingestion:
    def __init__(self, store, warehouse, document_ontology, transport=None, credentials=None, clock=time.time):
        self.store,self.warehouse,self.documents=store,warehouse,document_ontology
        self.transport,self.credentials,self.clock=transport,credentials,clock
        self.knowledge=Knowledge(store)
        self.stop=threading.Event();self.thread=threading.Thread(target=self.run,daemon=True)
        self.base=store.home/'ingestion';self.base.mkdir(exist_ok=True,mode=0o700)
        with store.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS kp_ingestion_configs(
              source_id TEXT PRIMARY KEY REFERENCES sources(id),provider TEXT NOT NULL,config TEXT NOT NULL,
              generation INTEGER NOT NULL DEFAULT 0,interval_seconds INTEGER NOT NULL,schedule_enabled INTEGER NOT NULL,
              next_due REAL NOT NULL,actor_id TEXT NOT NULL,last_run TEXT,error TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS kp_ingestion_runs(
              id TEXT PRIMARY KEY,source_id TEXT NOT NULL,actor_id TEXT NOT NULL,idempotency_key TEXT NOT NULL,
              request_hash TEXT NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL,
              UNIQUE(source_id,idempotency_key));
            CREATE TABLE IF NOT EXISTS kp_ingestion_versions(
              id TEXT PRIMARY KEY,source_id TEXT NOT NULL,content_hash TEXT NOT NULL,manifest TEXT NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS kp_ingestion_objects(
              id TEXT PRIMARY KEY,source_id TEXT NOT NULL,external_key TEXT NOT NULL,revision_id TEXT NOT NULL,
              availability TEXT NOT NULL,UNIQUE(source_id,external_key));
            CREATE TABLE IF NOT EXISTS kp_ingestion_object_versions(
              object_id TEXT NOT NULL,revision_id TEXT NOT NULL,content_hash TEXT,blob_path TEXT,
              native_version TEXT,availability TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(object_id,revision_id));
            ''')
            db.execute("UPDATE kp_ingestion_runs SET state='interrupted' WHERE state='running'")

    def authorize(self, actor, write=False):
        current=self.store.one('SELECT * FROM users WHERE id=?',(actor['id'],))
        if not current:raise Problem('身份已失效。',401)
        actor.update(principal(current))
        if write and (actor['role']!='admin' or actor.get('credential_kind') in {'integration','api_key'}):
            raise Problem('仅管理员会话可配置或执行来源采集。',403)

    def source(self,key,actor,enabled=False):
        self.authorize(actor)
        source=self.knowledge.source(key,actor,enabled=enabled)
        cfg=self.store.one('SELECT * FROM kp_ingestion_configs WHERE source_id=?',(key,))
        if not cfg:raise Problem('受管采集来源不存在。',404)
        return source,cfg

    def add(self,body,actor):
        self.authorize(actor,True)
        config=dict(body.config)
        if body.provider in {'file','directory','git'}:
            if set(config)!={'root'}:raise Problem('本地来源仅接收root。',400)
            path=Path(config['root']).expanduser().absolute()
            # Reuse the established file/Git scanner limits and secret exclusions.
            snapshot({'kind':body.provider,'root':str(path)})
            config={'root':str(path)}
        else:
            from .source_connectors import validate_config
            config=validate_config(body.provider,config)
        folder=self.base/uid();folder.mkdir(mode=0o700)
        key=self.knowledge.add_source(body.name,'directory',str(folder),body.groups,actor['username'])
        now=self.clock()
        with self.store.transaction() as db:
            db.execute('INSERT INTO kp_ingestion_configs VALUES (?,?,?,0,?,?,?,?,NULL,\'\')',
                (key,body.provider,encoded(config),body.interval_seconds,int(body.schedule_enabled),now,actor['id']))
        if body.credential:
            if not self.credentials:raise Problem('凭据后端不可用，未保存密钥。',409)
            self.credentials.set(key,body.credential.get_secret_value())
        if body.auto_extract:self.documents.watch(key,actor)
        return self.public(key,actor)

    def update_config(self,key,config,actor):
        self.authorize(actor,True)
        source,cfg=self.source(key,actor,True)
        if cfg['provider']!='metabase':
            raise Problem('仅支持更新已登记的 Metabase 采集配置。',400)
        from .source_connectors import validate_config
        normalized=validate_config(cfg['provider'],config)
        if normalized['base_url']!=json.loads(cfg['config'])['base_url']:
            raise Problem('已登记来源的入口已绑定凭据，变更主机须登记新来源。',409)
        with self.store.transaction() as db:
            active=db.execute("SELECT id FROM kp_ingestion_runs WHERE source_id=? AND state IN ('queued','running')",(key,)).fetchone()
            if active:
                raise Problem('该来源正在采集或已排队，请完成后再更新配置。',409)
            db.execute('UPDATE kp_ingestion_configs SET config=?,generation=generation+1,next_due=? WHERE source_id=?',
                (encoded(normalized),self.clock()+cfg['interval_seconds'],key))
            audit(db,actor['username'],'ingestion.config_updated',key,{'provider':cfg['provider']})
        return self.public(key,actor)

    def public(self,key,actor):
        source,cfg=self.source(key,actor)
        return {'id':key,'name':source['name'],'provider':cfg['provider'],'enabled':bool(source['enabled']),
            'groups':json.loads(source['groups_json']),'schedule_enabled':bool(cfg['schedule_enabled']),
            'interval_seconds':cfg['interval_seconds'],'next_due':cfg['next_due'],'generation':cfg['generation'],
            'last_run':cfg['last_run'],'error':cfg['error'],
            'credential_configured':bool(self.credentials and self.credentials.get(key)) if cfg['provider']=='metabase' else None,
            'config':json.loads(cfg['config']) if actor['role']=='admin' else {},
            'auto_extract':bool(self.store.one('SELECT source_id FROM kp_document_ontology_sources WHERE source_id=?',(key,)))}

    def list(self,actor):
        self.authorize(actor);items=[]
        for cfg in self.store.rows('SELECT source_id FROM kp_ingestion_configs'):
            try:items.append(self.public(cfg['source_id'],actor))
            except Problem:continue
        return {'items':items}

    def policy(self,key,body,actor):
        self.authorize(actor,True);self.source(key,actor)
        with self.store.transaction() as db:
            db.execute('UPDATE sources SET enabled=?,groups_json=? WHERE id=?',(int(body.enabled),encoded(body.groups),key))
            db.execute('UPDATE kp_ingestion_configs SET generation=generation+1,schedule_enabled=?,interval_seconds=?,next_due=? WHERE source_id=?',
                (int(body.schedule_enabled),body.interval_seconds,self.clock()+body.interval_seconds,key))
            if not body.enabled:
                db.execute("UPDATE kp_ingestion_runs SET state='cancelled' WHERE source_id=? AND state='queued'",(key,))
            audit(db,actor['username'],'ingestion.policy',key)
        return {'id':key,'updated':True}

    def credential(self,key,value,actor):
        self.authorize(actor,True);self.source(key,actor)
        if not self.credentials:raise Problem('凭据后端不可用。',409)
        self.credentials.set(key,value)
        with self.store.transaction() as db:
            db.execute('UPDATE kp_ingestion_configs SET generation=generation+1 WHERE source_id=?',(key,))
            audit(db,actor['username'],'ingestion.credential_saved',key)
        return {'id':key,'credential_configured':True}

    def _queue(self,db,key,cfg,actor_id,idem):
        request_hash=sha({'source':key,'generation':cfg['generation']})
        previous=db.execute('SELECT * FROM kp_ingestion_runs WHERE source_id=? AND idempotency_key=?',(key,idem)).fetchone()
        if previous:
            if previous['request_hash']!=request_hash:raise Problem('同一提交标识的来源配置已改变。',409)
            return previous['id']
        current=db.execute("SELECT id FROM kp_ingestion_runs WHERE source_id=? AND state IN ('queued','running')",(key,)).fetchone()
        if current:raise Problem('该来源已有采集运行。',409)
        run_id='ing_'+uid();payload={'id':run_id,'source_id':key,'config_generation':cfg['generation'],
            'state':'queued','created':self.clock(),'summary':None,'revision_id':None,'changes':[]}
        db.execute('INSERT INTO kp_ingestion_runs VALUES (?,?,?,?,?,?,?,?)',
            (run_id,key,actor_id,idem,request_hash,'queued',encoded(payload),payload['created']))
        return run_id

    def enqueue(self,key,idem,actor):
        self.authorize(actor,True);source,cfg=self.source(key,actor,True)
        with self.store.transaction() as db:run_id=self._queue(db,key,cfg,actor['id'],idem)
        return self.get_run(run_id,actor)

    def get_run(self,key,actor):
        row=self.store.one('SELECT * FROM kp_ingestion_runs WHERE id=?',(key,))
        if not row:raise Problem('采集运行不存在。',404)
        self.source(row['source_id'],actor)
        return json.loads(row['payload'])|{'state':row['state']}

    def runs(self,actor):
        self.authorize(actor);items=[]
        for row in self.store.rows('SELECT id,source_id FROM kp_ingestion_runs ORDER BY created DESC LIMIT 100'):
            try:items.append(self.get_run(row['id'],actor))
            except Problem:continue
        return {'items':items}

    def versions(self,key,actor):
        self.source(key,actor)
        return {'items':self.store.rows('SELECT id,source_id,content_hash,created FROM kp_ingestion_versions WHERE source_id=? ORDER BY created DESC,id DESC',(key,))}

    def objects(self,key,actor):
        self.source(key,actor)
        return {'items':self.store.rows('SELECT * FROM kp_ingestion_objects WHERE source_id=? ORDER BY external_key',(key,))}

    def object(self,key,actor):
        row=self.store.one('SELECT * FROM kp_ingestion_objects WHERE id=?',(key,))
        if not row:raise Problem('采集对象不存在。',404)
        self.source(row['source_id'],actor)
        versions=self.store.rows('SELECT * FROM kp_ingestion_object_versions WHERE object_id=? ORDER BY (revision_id=?) DESC,created DESC,rowid DESC LIMIT 30',(key,row['revision_id']))
        for version in versions:
            path=Path(version.pop('blob_path') or '')
            try:version['content']=path.read_text() if path.is_file() and path.stat().st_size<=200000 and path.suffix=='.txt' else None
            except UnicodeError:version['content']=None
        texts=[v['content'] for v in versions if v.get('content') is not None]
        diff='\n'.join(difflib.unified_diff((texts[1] if len(texts)>1 else '').splitlines(),(texts[0] if texts else '').splitlines(),fromfile='上个来源版本',tofile='当前来源版本'))
        return dict(row,deleted=False,versions=versions,diff=diff)

    def collect(self,cfg):
        config=json.loads(cfg['config'])
        if cfg['provider'] in {'file','directory','git'}:
            return snapshot({'kind':cfg['provider'],'root':config['root']})
        from .source_connectors import collect
        return collect(cfg['provider'],config,self.warehouse,
            self.credentials.get(cfg['source_id']) if self.credentials else None,self.transport)

    def step(self):
        with self.store.transaction() as db:
            if db.execute("SELECT id FROM kp_ingestion_runs WHERE state='running'").fetchone():return False
            row=db.execute("SELECT * FROM kp_ingestion_runs WHERE state='queued' ORDER BY created,rowid LIMIT 1").fetchone()
            if not row:return False
            db.execute("UPDATE kp_ingestion_runs SET state='running' WHERE id=? AND state='queued'",(row['id'],))
        run=json.loads(row['payload']);run['state']='running'
        try:
            owner=self.store.one('SELECT * FROM users WHERE id=?',(row['actor_id'],))
            if not owner:raise Problem('采集身份已失效。',403)
            actor=principal(owner);self.authorize(actor,True)
            source,cfg=self.source(row['source_id'],actor,True)
            if cfg['generation']!=run['config_generation']:raise Problem('来源策略已变化，运行作废。',409)
            items=self.collect(cfg)
            if len(items)>500 or sum(len(i.raw) for i in items)>60*1024*1024:raise Problem('采集超出500对象/60MB限制。',413)
            manifest={item.key:{'sha256':item.checksum,'native_version':item.version} for item in items}
            if len(manifest)!=len(items):raise Problem('来源返回重复对象身份。',409)
            last_success=self.store.one("SELECT payload FROM kp_ingestion_runs WHERE source_id=? AND state='succeeded' ORDER BY created DESC,rowid DESC LIMIT 1",(row['source_id'],))
            previous=self.store.one('SELECT manifest FROM kp_ingestion_versions WHERE id=?',(json.loads(last_success['payload'])['revision_id'],)) if last_success else None
            old=json.loads(previous['manifest']) if previous else {}
            changes=[];counts={'added':0,'changed':0,'missing':0,'unchanged':0}
            for key in sorted(set(old)|set(manifest)):
                state='missing' if key not in manifest else 'added' if key not in old else 'unchanged' if manifest[key]==old[key] else 'changed'
                counts[state]+=1
                if state!='unchanged':changes.append({'key':key,'state':state,'before':old.get(key),'after':manifest.get(key)})
            known_keys={o['external_key'] for o in self.store.rows('SELECT external_key FROM kp_ingestion_objects WHERE source_id=?',(row['source_id'],))}
            missing_keys=(known_keys|set(old))-set(manifest)
            counts['missing']=len(missing_keys)
            revision_id='ingrev_'+sha({'source':row['source_id'],'manifest':manifest})[:40]
            switch_snapshot=not last_success or json.loads(last_success['payload'])['revision_id']!=revision_id
            folder=self.base/row['id'];folder.mkdir(exist_ok=True,mode=0o700)
            blobs={}
            for item in items:
                relative=Path(item.key)
                if relative.is_absolute() or '..' in relative.parts:raise Problem('拒绝跨目录对象路径。',400)
                output=folder/relative;output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                output.write_bytes(item.raw);output.chmod(0o600)
                blob=self.base/(item.checksum+('.txt' if b'\x00' not in item.raw[:2000] else '.bin'))
                if not blob.exists():blob.write_bytes(item.raw);blob.chmod(0o600)
                blobs[item.key]=str(blob)
            # Missing objects get an explicit quarantine revision, never a
            # fabricated upstream deletion or silent reuse of the old text.
            for key in missing_keys:
                output=folder/key;output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                output.write_text('SOURCE_UNAVAILABLE_REQUIRES_REVIEW\n本次完整采集未返回该对象；未推断删除，历史原件保留。\n')
                output.chmod(0o600)
            now=self.clock()
            with self.store.transaction() as db:
                current=db.execute('SELECT * FROM sources WHERE id=?',(row['source_id'],)).fetchone()
                policy=db.execute('SELECT generation FROM kp_ingestion_configs WHERE source_id=?',(row['source_id'],)).fetchone()
                user=db.execute('SELECT * FROM users WHERE id=?',(actor['id'],)).fetchone()
                if not current['enabled'] or policy['generation']!=run['config_generation'] or not user or user['role']!='admin' or not can_read(principal(user),current):
                    raise Problem('采集期间来源/权限变化，拒绝提交迟到结果。',409)
                db.execute('INSERT OR IGNORE INTO kp_ingestion_versions VALUES (?,?,?,?,?)',
                    (revision_id,row['source_id'],sha(manifest),encoded(manifest),now))
                for change in changes:
                    key=change['key'];obj_id='ingobj_'+sha({'source':row['source_id'],'key':key})[:40]
                    available='missing_review' if change['state']=='missing' else 'current'
                    metadata=manifest.get(key,{})
                    db.execute('INSERT INTO kp_ingestion_objects VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision_id=excluded.revision_id,availability=excluded.availability',
                        (obj_id,row['source_id'],key,revision_id,available))
                    db.execute('INSERT OR IGNORE INTO kp_ingestion_object_versions VALUES (?,?,?,?,?,?,?)',
                        (obj_id,revision_id,metadata.get('sha256'),blobs.get(key),metadata.get('native_version'),available,now))
                if switch_snapshot:
                    db.execute('UPDATE sources SET root=? WHERE id=?',(str(folder),row['source_id']))
                    # Source pointer and work request commit together. Revoking
                    # old leases makes their late apply_snapshot fail closed.
                    db.execute("UPDATE jobs SET state='cancelled',lease_token=NULL,lease_until=0 WHERE source_id=? AND state IN ('queued','running')",(row['source_id'],))
                    document_job=uid()
                    db.execute("INSERT INTO jobs(id,source_id,state,due,created) VALUES (?,?,'queued',?,?)",(document_job,row['source_id'],time.time(),time.time()))
                    run['knowledge_job_id']=document_job
                run.update(state='succeeded',summary=counts,changes=changes,revision_id=revision_id,finished=now)
                db.execute('UPDATE kp_ingestion_runs SET state=?,payload=? WHERE id=?',(run['state'],encoded(run),row['id']))
                db.execute("UPDATE kp_ingestion_configs SET last_run=?,error='' WHERE source_id=?",(row['id'],row['source_id']))
                audit(db,actor['username'],'ingestion.succeeded',row['id'],{'revision':revision_id,'summary':counts})
        except Exception as exc:
            run.update(state='failed',finished=self.clock(),error=str(exc) if isinstance(exc,Problem) else '来源采集失败，保留原快照；未推断对象删除。')
            with self.store.transaction() as db:
                db.execute('UPDATE kp_ingestion_runs SET state=?,payload=? WHERE id=?',(run['state'],encoded(run),row['id']))
                db.execute('UPDATE kp_ingestion_configs SET last_run=?,error=? WHERE source_id=?',(row['id'],run['error'],row['source_id']))
        return True

    def tick(self,actor=None):
        if actor:self.authorize(actor,True)
        now=self.clock()
        with self.store.transaction() as db:
            due=db.execute('SELECT c.* FROM kp_ingestion_configs c JOIN sources s ON s.id=c.source_id WHERE c.schedule_enabled=1 AND s.enabled=1 AND c.next_due<=?',(now,)).fetchall()
            for cfg in due:
                try:self._queue(db,cfg['source_id'],cfg,cfg['actor_id'],'timer:'+str(cfg['generation'])+':'+str(cfg['next_due']))
                except Problem:pass
                db.execute('UPDATE kp_ingestion_configs SET next_due=? WHERE source_id=?',(now+cfg['interval_seconds'],cfg['source_id']))
        return {'processed':bool(self.step())}

    def run(self):
        while not self.stop.is_set():
            try:self.tick()
            except Exception:pass
            self.stop.wait(1)


class IngestionBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=2,max_length=100)
    provider:str
    config:dict
    interval_seconds:int=Field(default=3600,ge=60,le=604800)
    schedule_enabled:bool=False
    auto_extract:bool=False
    groups:list[str]=Field(default_factory=lambda:['team'],min_length=1,max_length=30)
    credential:SecretStr|None=None


class IngestionPolicy(BaseModel):
    model_config=ConfigDict(extra='forbid')
    enabled:bool
    groups:list[str]=Field(default_factory=lambda:['team'],min_length=1,max_length=30)
    schedule_enabled:bool
    interval_seconds:int=Field(ge=60,le=604800)


class ScanBody(BaseModel):
    model_config=ConfigDict(extra='forbid')
    idempotency_key:str=Field(min_length=8,max_length=100)


class ConnectorCredential(BaseModel):
    model_config=ConfigDict(extra='forbid')
    credential:SecretStr


class IngestionConfigUpdate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    config:dict


def install_ingestion(app,store,warehouse,documents,user,transport=None,credentials=None,clock=time.time):
    service=Ingestion(store,warehouse,documents,transport,credentials,clock)
    app.state.ingestion=service
    prefix='/api/ingestion'
    @app.get(prefix+'/sources')
    def sources(request:Request):return service.list(user(request))
    @app.post(prefix+'/sources')
    def add(body:IngestionBody,request:Request):return service.add(body,user(request,{'admin'}))
    @app.patch(prefix+'/sources/{key}/config')
    def update_config(key:str,body:IngestionConfigUpdate,request:Request):
        return service.update_config(key,body.config,user(request,{'admin'}))
    @app.patch(prefix+'/sources/{key}')
    def policy(key:str,body:IngestionPolicy,request:Request):return service.policy(key,body,user(request,{'admin'}))
    @app.post(prefix+'/sources/{key}/credential')
    def credential(key:str,body:ConnectorCredential,request:Request):return service.credential(key,body.credential.get_secret_value(),user(request,{'admin'}))
    @app.post(prefix+'/sources/{key}/scan')
    def scan(key:str,body:ScanBody,request:Request):return service.enqueue(key,body.idempotency_key,user(request,{'admin'}))
    @app.get(prefix+'/runs')
    def runs(request:Request):return service.runs(user(request))
    @app.get(prefix+'/runs/{key}')
    def run(key:str,request:Request):return service.get_run(key,user(request))
    @app.get(prefix+'/sources/{key}/versions')
    def versions(key:str,request:Request):return service.versions(key,user(request))
    @app.get(prefix+'/sources/{key}/objects')
    def objects(key:str,request:Request):return service.objects(key,user(request))
    @app.get(prefix+'/objects/{key}')
    def obj(key:str,request:Request):return service.object(key,user(request))
    @app.post(prefix+'/tick')
    def tick(request:Request):return service.tick(user(request,{'admin'}))
    return service
