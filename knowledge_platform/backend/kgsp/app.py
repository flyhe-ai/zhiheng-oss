from __future__ import annotations
import csv
import io
import json
import os
import secrets
import sqlite3
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT)) if str(ROOT) not in sys.path else None
from fastapi import FastAPI, Request, Response, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from .store import initialize, seed, APP_ROOT, decode_version
from .platform import Platform, RunWorker
from .kb.auth import session_user, create_user, verify_password, digest, principal
from .kb.service import Problem, Knowledge, audit
from .kb.catalog import Catalog
from .kb.worker import Worker
from .kb.parsers import MAX_BYTES, SUPPORTED
from .ecommerce import Ecommerce
from .ecommerce_worker import EcommerceWorker
from .warehouse import SparkWarehouse
from .ontology import read_model
from .openspg import OpenSPGReader
from .candidates import Candidates
from .development import install_development
from .document_ontology import DocumentOntology
from .evaluation_runs import install_evaluation

class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')
class Credentials(Body):
    username:str=Field(min_length=1,max_length=64)
    password:str=Field(min_length=12,max_length=256)
    remember:bool=True
class QueryBody(Body):
    metrics:list[str]=Field(min_length=1,max_length=5)
    dimensions:list[str]=Field(default_factory=lambda:['fund_date'],max_length=5)
    start:str='2026-10-09'
    end:str='2026-10-13'
    filters:dict[str,list[str]]=Field(default_factory=dict)
class MetricTrialBinding(Body):
    id:str=Field(min_length=1,max_length=128)
    content_hash:str=Field(min_length=64,max_length=64,pattern='^[a-f0-9]{64}$')
    standard_id:str|None=Field(default=None,min_length=1,max_length=128)
    standard_version:int|None=Field(default=None,ge=1,strict=True)

class EcommerceQuery(Body):
    metric_id:str=Field(max_length=80)
    start:str=Field(max_length=10)
    end:str=Field(max_length=10)
    partition:str=Field(max_length=10)
    candidate_binding:MetricTrialBinding|None=None
    expected_hash:str|None=Field(default=None,max_length=64)
    expected_plan_hash:str|None=Field(default=None,max_length=64)
    idempotency_key:str|None=Field(default=None,min_length=1,max_length=128)
class DraftBody(Body):
    changes:dict
    reason:str=Field(min_length=1,max_length=2000)
class UpdateBody(Body):
    changes:dict
    expected_hash:str
class Decision(Body):
    expected_hash:str
    approve:bool=True

class CandidateImport(Body):
    document:dict
    source_name:str=Field(min_length=1,max_length=200)
    source_revision:str=Field(min_length=1,max_length=200)

class CandidateDecision(Body):
    expected_hash:str
    approve:bool=True
    reason:str=Field(min_length=1,max_length=500)
    evidence_note:str=Field(min_length=1,max_length=2000)
class SourceBody(Body):
    name:str=Field(min_length=1,max_length=100)
    kind:Literal['file','directory','git']
    root:str=Field(min_length=1,max_length=2000)
class DocumentOntologyBody(Body):
    revision_id:str=Field(min_length=1,max_length=100)
class SourcePolicy(Body):
    enabled:bool
    groups:list[str]=Field(default_factory=lambda:['team'],max_length=30)
class UserBody(Credentials):
    role:Literal['reader','reviewer','agent']='reader'
    groups:list[str]=Field(default_factory=lambda:['team'])

def create_app(home=None,run_workers=True,ecommerce_root=ROOT,warehouse=None,graph_reader=None,model_keyring=None,semantic_projector=None,ingestion_transport=None,ingestion_clock=time.time,integration_credentials=None,harness_config=None,harness_transport=None,harness_principals=None):
    from .network_policy import NetworkPolicy
    if harness_principals is not None and (not home or Path(home).resolve() == (APP_ROOT/'.local').resolve() or run_workers):
        raise ValueError('隔离主体需要独立工作目录并关闭后台 worker。')
    network=NetworkPolicy(testing=not run_workers)
    store=initialize(home or os.environ.get('ZHOSS_HOME',APP_ROOT/'.local'))
    if harness_principals is None:
        seed(store)
    platform=Platform(store);knowledge=Knowledge(store);catalog=Catalog(knowledge)
    ecommerce=Ecommerce(store,ecommerce_root)
    candidates=Candidates(store)
    from .semantic_access import SemanticAccess
    semantic_access=SemanticAccess(store)
    if graph_reader is None:
        try:
            graph_reader = OpenSPGReader()
        except Problem:
            graph_reader = None
    from .demo_warehouse import DemoWarehouse
    if warehouse is None:
        mode = os.environ.get('ZHOSS_MODE', 'spark')
        if mode not in ('demo', 'spark'):
            raise ValueError('ZHOSS_MODE must be demo or spark')
        warehouse = DemoWarehouse() if mode == 'demo' else SparkWarehouse()
    demo = isinstance(warehouse, DemoWarehouse)
    ecommerce.demo = demo
    with store.transaction() as db:
        db.execute("INSERT OR IGNORE INTO kp_settings(key,value) VALUES ('warehouse_mode',?)", ('demo' if demo else 'spark',))
        if db.execute("SELECT value FROM kp_settings WHERE key='warehouse_mode'").fetchone()[0] != ('demo' if demo else 'spark'):
            raise ValueError('切换演示与外部数仓时请使用独立的 --home 目录。')
    ecworker=EcommerceWorker(ecommerce,warehouse)
    worker=RunWorker(platform);kbworker=Worker(knowledge)
    @asynccontextmanager
    async def life(app):
        if run_workers:worker.thread.start();kbworker.thread.start();ecworker.thread.start();document_ontology.thread.start();ingestion.thread.start();app.state.metric_queries.thread.start()
        if run_workers:app.state.operations.thread.start()
        yield
        worker.stop.set();kbworker.stop.set();ecworker.stop.set();document_ontology.stop.set();ingestion.stop.set();app.state.metric_queries.stop.set()
        app.state.operations.stop.set()
        if run_workers:worker.thread.join(5);kbworker.thread.join(5);ecworker.thread.join(15);document_ontology.thread.join(5);ingestion.thread.join(5);app.state.metric_queries.thread.join(5)
        if run_workers:app.state.operations.thread.join(5)
        gateway=getattr(app.state,'harness_gateway',None)
        if gateway:await gateway.aclose()
    app=FastAPI(title='知衡 · 企业知识与语义工作台',version='0.4.0',lifespan=life,docs_url=None,redoc_url=None)
    app.state.store=store;app.state.platform=platform;app.state.worker=worker
    app.state.ecommerce_worker=ecworker
    app.state.semantic_access=semantic_access

    @app.exception_handler(Problem)
    async def problem(request,exc):return JSONResponse({'detail':str(exc)},status_code=exc.status)
    @app.exception_handler(ValueError)
    async def value_error(request,exc):return JSONResponse({'detail':str(exc)},status_code=400)
    @app.exception_handler(sqlite3.IntegrityError)
    async def conflict(request,exc):return JSONResponse({'detail':'记录冲突或引用失效，请刷新。'},status_code=409)

    def user(request,roles=None):
        if harness_principals is not None:
            # This explicitly constructed app exposes only the grounded chat path.
            # Source administration and the fixture's business grants remain independent.
            path=request.url.path.rstrip('/')
            if path in {'/api/chat/business-answer','/api/chat/sql-preview','/api/chat/history/turn',
                        '/api/semantic/v1/metrics/approvals','/api/semantic/v1/metrics/runs',
                        '/api/semantic/v1/query','/api/ecommerce/query','/api/query',
                        '/api/semantic/v1/evidence/warehouse-checks'} and request.method=='POST':
                raise Problem('隔离会话仅支持有证据的语义问答。',403)
            if path.startswith('/api/semantic/v1/metrics/runs/'):
                raise Problem('隔离会话仅支持有证据的语义问答。',403)
        header=request.headers.get('authorization','')
        key=header[7:] if header.startswith('Bearer ') else None
        if header:
            current=semantic_access.authenticate(key) or (session_user(store,api_key=key) if key else None)
            if current and current.get('credential_kind')!='integration':current=current|{'credential_kind':'api_key'}
        else:
            current=session_user(store,request.cookies.get('zhoss_session'))
            if current:current=current|{'credential_kind':'cookie'}
        if not current:raise Problem('请先登录工作空间。',401)
        if current.get('credential_kind')=='integration' and (roles is not None or not semantic_access.allowed(request.method,request.url.path,current)):
            raise Problem('该集成令牌仅允许语义只读服务。',403)
        if roles and current['role'] not in roles:raise Problem('当前身份无权执行此操作。',403)
        if harness_principals is not None and request.method=='GET' and path.startswith('/api/semantic/v1/answers/'):
            current=app.state.chat_history.isolated_answer_reader(
                path.rsplit('/',1)[-1],current,digest(request.cookies.get('zhoss_session','')))
        return current

    @app.middleware('http')
    async def boundary(request,call_next):
        host=request.headers.get('host','')
        if host.split(':')[0].lower() not in network.hosts:
            return JSONResponse({'detail':'主机不在显式访问范围。'},status_code=403)
        header=request.headers.get('authorization','')
        key=header[7:] if header.startswith('Bearer ') else None
        integration=semantic_access.authenticate(key)
        if key and key.startswith('zhro_'):
            if not integration:return JSONResponse({'detail':'集成认证已失效。'},status_code=401)
            if not semantic_access.allowed(request.method,request.url.path,integration):
                return JSONResponse({'detail':'集成访问仅允许语义只读端点。'},status_code=403)
        origin=request.headers.get('origin')
        if request.url.path=='/mcp' and origin and origin not in network.origins(request):
            return JSONResponse({'detail':'MCP Origin 不匹配。'},status_code=403)
        if request.method in {'POST','PATCH','PUT','DELETE'}:
            bearer=integration or (header.startswith('Bearer ') and session_user(store,api_key=header[7:]))
            if not bearer and request.headers.get('origin') not in network.origins(request):
                return JSONResponse({'detail':'修改操作需要同源请求。'},status_code=403)
        response=await call_next(request)
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Referrer-Policy':'no-referrer',
            'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    def login_response(response,user_id,remember=True,previous_token=None):
        token=secrets.token_urlsafe(40)
        lifetime=30*24*3600 if remember else 8*3600
        with store.transaction() as db:
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            if previous_token:db.execute('DELETE FROM sessions WHERE token_hash=?',(digest(previous_token),))
            db.execute('INSERT INTO sessions VALUES (?,?,?)',(digest(token),user_id,time.time()+lifetime))
        response.set_cookie('zhoss_session',token,httponly=True,samesite='strict',max_age=lifetime,secure=network.secure)

    @app.get('/health')
    def health():return {'service':'knowledge-platform','status':'ok','version':'0.4.0','semapilot_dependency':False,'instance':os.environ.get('ZHOSS_INSTANCE','test')}
    @app.get('/api/status')
    def status(request:Request):
        try:current=user(request)
        except Problem:current=None
        return {'requires_setup':not bool(store.one('SELECT id FROM users LIMIT 1')),'user':current,
            'version':'0.4.0','demo':demo,'mode':'本机合成订单' if demo else '电商只读试算与历史验证','storage':'SQLite WAL','openmetadata':'未接入',
            'external_model':'已配置（按需调用）' if app.state.models.status()['configured'] else '未配置'}
    @app.post('/api/setup')
    def setup(body:Credentials,response:Response):
        with store.transaction() as db:
            if db.execute('SELECT id FROM users LIMIT 1').fetchone():raise Problem('工作空间已初始化。',409)
            key=create_user(db,body.username,body.password,'admin',['team'])
            audit(db,body.username,'workspace.created',key)
        login_response(response,key,body.remember)
        return {'ok':True}
    @app.post('/api/login')
    def login(body:Credentials,response:Response):
        row=store.one('SELECT * FROM users WHERE username=?',(body.username,))
        if not row or not verify_password(body.password,row['password']):raise Problem('用户名或密码不正确。',401)
        login_response(response,row['id'],body.remember);return {'ok':True}
    @app.post('/api/logout')
    def logout(request:Request,response:Response):
        session_token=request.cookies.get('zhoss_session','')
        actor=session_user(store,session_token) if session_token else None
        gateway=getattr(app.state,'harness_gateway',None)
        if actor and gateway:gateway.cancel_session(actor['id'],session_token)
        with store.transaction() as db:db.execute('DELETE FROM sessions WHERE token_hash=?',(digest(session_token),))
        response.delete_cookie('zhoss_session');return {'ok':True}
    @app.post('/api/session/remember')
    def remember_session(request:Request,response:Response):
        actor=user(request);session_token=request.cookies.get('zhoss_session')
        gateway=getattr(app.state,'harness_gateway',None)
        if gateway:gateway.cancel_session(actor['id'],session_token)
        login_response(response,actor['id'],remember=True,previous_token=session_token)
        return {'ok':True,'remember_days':30}
    @app.get('/api/users')
    def users(request:Request):
        user(request,{'admin'});return [principal(r) for r in store.rows('SELECT * FROM users ORDER BY username')]
    @app.post('/api/users')
    def users_add(body:UserBody,request:Request):
        actor=user(request,{'admin'})
        with store.transaction() as db:
            key=create_user(db,body.username,body.password,body.role,body.groups)
            audit(db,actor['username'],'user.created',key,{'role':body.role})
        return {'id':key}
    @app.get('/api/catalog')
    def metric_list(request:Request):return platform.metrics(user(request))
    @app.get('/api/ecommerce/catalog')
    def ecommerce_catalog(request:Request, include_directory:bool=False, include_family:bool=False):
        actor=user(request)
        data=ecommerce.family_catalog(actor) if include_family else ecommerce.catalog(actor)
        if include_directory:
            data['items'] += app.state.metric_governance.directory_items(actor)
        return data
    @app.get('/api/ecommerce/connection')
    def ecommerce_connection(request:Request):
        ecommerce.authorize(user(request))
        return warehouse.status()
    @app.get('/api/ecommerce/graph/{metric_id}')
    def ecommerce_graph(metric_id:str,request:Request):
        actor=user(request)
        if metric_id.startswith('mgi_'):
            return app.state.metric_governance.directory_graph(metric_id,actor)
        return ecommerce.graph(metric_id,actor)
    @app.post('/api/ecommerce/preview')
    def ecommerce_preview(body:EcommerceQuery,request:Request):return ecommerce.preview(body.model_dump(),user(request))
    @app.post('/api/ecommerce/query')
    def ecommerce_query(body:EcommerceQuery,request:Request):return ecommerce.enqueue(body.model_dump(),user(request))
    @app.get('/api/ecommerce/runs')
    def ecommerce_runs(request:Request):return ecommerce.runs(user(request))
    @app.get('/api/ecommerce/runs/{key}')
    def ecommerce_run(key:str,request:Request):return ecommerce.run(key,user(request))
    @app.post('/api/ecommerce/runs/{key}/cancel')
    def ecommerce_cancel(key:str,request:Request):return ecommerce.cancel(key,user(request))
    @app.get('/api/context')
    def context(request:Request):
        actor=user(request);platform.scope(actor)
        if harness_principals is not None:
            # The isolated read-only workspace has no historical metric archive.
            return {'dimensions':[], 'limitations':[], 'metadata':{}, 'evidence_refs':[],
                    'filter_values':{}, 'versions':{}}
        definitions,versions,refs=platform.definitions(actor)
        from semantic_platform.engine import load_archive
        model,rows,meta=load_archive()
        return {'dimensions':model['dimensions'],'limitations':model['limitations'],'metadata':meta,'evidence_refs':refs,
            'filter_values':{key:sorted({str(r[key]) for r in rows}) for key in model['dimensions'] if key!='fund_date'},'versions':versions}
    @app.get('/api/metrics/{metric_id}')
    def metric_detail(metric_id:str,request:Request):
        actor=user(request);value=platform.metric(metric_id,actor)
        value['versions']=[{'id':r['id'],'number':r['number'],'created':r['created'],'actor':r['actor'],'content_hash':r['content_hash']} for r in store.rows('SELECT * FROM kp_versions WHERE metric_id=? ORDER BY number DESC',(metric_id,))]
        return value
    @app.post('/api/metrics/{metric_id}/drafts')
    def draft(metric_id:str,body:DraftBody,request:Request):return platform.create_change(metric_id,body.changes,body.reason,user(request))
    @app.post('/api/metrics/{metric_id}/withdraw')
    def withdraw(metric_id:str,body:Decision,request:Request):
        actor=user(request,{'admin','reviewer'});current=platform.metric(metric_id,actor)
        if current['content_hash']!=body.expected_hash:raise Problem('版本已变化。',409)
        with store.transaction() as db:
            if db.execute('SELECT current_version FROM kp_metrics WHERE id=?',(metric_id,)).fetchone()[0]!=current['id']:raise Problem('版本已变化。',409)
            db.execute("UPDATE kp_metrics SET state='withdrawn' WHERE id=?",(metric_id,));audit(db,actor['username'],'metric.withdrawn',metric_id)
        return {'ok':True}
    @app.get('/api/changes')
    def changes(request:Request):
        actor=user(request);platform.scope(actor,True)
        result=[]
        for row in store.rows('SELECT id FROM kp_changes ORDER BY created DESC LIMIT 100'):
            try:result.append(platform.change(row['id'],actor))
            except Problem:pass
        return result
    @app.get('/api/changes/{key}')
    def change(key:str,request:Request):return platform.change(key,user(request))
    @app.patch('/api/changes/{key}')
    def update(key:str,body:UpdateBody,request:Request):return platform.update_change(key,body.changes,body.expected_hash,user(request))
    @app.post('/api/changes/{key}/validate')
    def validate(key:str,request:Request):return platform.enqueue('validation',{},user(request),key)
    @app.post('/api/changes/{key}/decision')
    def decide(key:str,body:Decision,request:Request):return platform.decide(key,body.expected_hash,body.approve,user(request))
    @app.post('/api/changes/{key}/publish')
    def publish(key:str,body:Decision,request:Request):return platform.publish(key,body.expected_hash,user(request))
    @app.post('/api/query')
    def query(body:QueryBody,request:Request):return platform.enqueue('query',body.model_dump(),user(request))
    @app.post('/api/validation')
    def validate_all(request:Request):return platform.enqueue('validation',{},user(request))
    @app.get('/api/runs')
    def runs(request:Request):
        actor=user(request);platform.scope(actor)
        records=[]
        for r in store.rows('SELECT id FROM kp_runs WHERE actor_id=? ORDER BY created DESC LIMIT 30',(actor['id'],)):
            try:records.append(platform.run(r['id'],actor))
            except Problem:pass
        return records
    @app.get('/api/runs/{key}')
    def run(key:str,request:Request):return platform.run(key,user(request))
    @app.post('/api/runs/{key}/cancel')
    def cancel(key:str,request:Request):return platform.cancel(key,user(request))
    @app.get('/api/runs/{key}/export')
    def export(key:str,request:Request):
        row=platform.run(key,user(request))
        if row['state']!='succeeded' or row['kind']!='query':raise Problem('该运行没有可导出的查询结果。',409)
        data=row['result']['rows'];out=io.StringIO();writer=csv.writer(out)
        if data:
            columns=list(data[0]);writer.writerow(columns)
            for r in data:
                writer.writerow([("'"+str(r[c])) if c in row['query']['dimensions'] and isinstance(r[c],str) and r[c][:1] in '=+-@\t\r' else r[c] for c in columns])
        return PlainTextResponse('\ufeff'+out.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="query-{key}.csv"'})
    @app.get('/api/knowledge')
    def documents(request:Request,q:str='',status:str='all',source_id:str=''):return catalog.list(user(request),q=q,status=status,limit=100,source_id=source_id or None)
    @app.get('/api/knowledge/{key}')
    def document(key:str,request:Request):return catalog.detail(key,user(request))
    @app.get('/api/knowledge/{key}/versions/{rev}')
    def document_content(key:str,rev:str,request:Request):return catalog.content(key,rev,user(request))
    @app.get('/api/knowledge/{key}/original/{rev}')
    def document_original(key:str,rev:str,request:Request):
        obj,version=catalog.revision(key,rev,user(request))
        return FileResponse(store.blobs/version['content_hash'],filename=obj['name'],media_type='application/octet-stream')
    @app.get('/api/evidence/{key}')
    def evidence(key:str,request:Request):
        result=knowledge.evidence(key,user(request));result.pop('content_hash',None);return result
    @app.get('/api/sources')
    def sources(request:Request):return knowledge.source_list(user(request))
    @app.post('/api/sources')
    def source_add(body:SourceBody,request:Request):
        actor=user(request,{'admin'});return {'id':knowledge.add_source(body.name,body.kind,body.root,['team'],actor['username'])}
    @app.patch('/api/sources/{key}')
    def source_policy(key:str,body:SourcePolicy,request:Request):
        knowledge.change_source(key,body.enabled,body.groups,user(request,{'admin'}));return {'ok':True}
    @app.post('/api/sources/{key}/scan')
    def source_scan(key:str,request:Request):
        knowledge.source(key,user(request,{'admin'}));return {'id':knowledge.enqueue(key)}
    @app.post('/api/uploads')
    async def upload(request:Request,filename:str,auto_ontology:bool=False):
        actor=user(request,{'admin'})
        if Path(filename).name!=filename or '\\' in filename or filename.startswith('.') or len(filename)>180 or Path(filename).suffix.lower() not in SUPPORTED:
            raise Problem('文件名或格式不支持。')
        data=bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data)>MAX_BYTES:raise Problem('文件超过 20MB。',413)
        folder=store.home/'uploads'/secrets.token_hex(10);folder.mkdir(parents=True)
        path=folder/filename;path.write_bytes(data);path.chmod(0o600)
        source_id=knowledge.add_source(filename,'file',str(path),['team'],actor['username'])
        if auto_ontology:document_ontology.watch(source_id,actor)
        return {'id':source_id}
    @app.get('/api/document-changes')
    def document_changes(request:Request):return knowledge.proposals(user(request))
    @app.get('/api/document-changes/{key}')
    def document_change(key:str,request:Request):
        row,source=knowledge.proposal(key,user(request));return row|{'payload':json.loads(row['payload'])}
    @app.post('/api/document-changes/{key}/decision')
    def document_decision(key:str,body:Decision,request:Request):
        knowledge.decide(key,body.expected_hash,body.approve,user(request));return {'ok':True}
    @app.get('/api/jobs')
    def jobs(request:Request):
        actor=user(request,{'admin','reviewer'});visible={s['id'] for s in knowledge.source_list(actor)}
        return [r for r in store.rows('SELECT * FROM jobs ORDER BY created DESC LIMIT 50') if r['source_id'] in visible]
    @app.get('/api/audit')
    def audits(request:Request):
        user(request,{'admin'});return store.rows('SELECT * FROM audit ORDER BY id DESC LIMIT 100')
    def graph_access(request):
        actor=user(request);ecommerce.authorize(actor);platform.definitions(actor)
        return actor
    install_development(app,store,ecommerce,candidates,user,allow_local=not run_workers,model_keyring=model_keyring,warehouse=warehouse)
    install_evaluation(app,store,ecommerce,app.state.models,user)
    document_ontology=DocumentOntology(store,ecommerce,app.state.models)
    candidates.document_ontology=document_ontology
    app.state.document_ontology=document_ontology
    from .ingestion import install_ingestion
    from .source_connectors import IntegrationCredentials
    ingestion=install_ingestion(app,store,warehouse,document_ontology,user,ingestion_transport,
        integration_credentials or IntegrationCredentials(store.home),ingestion_clock)
    from .semantic_api import install_semantic
    install_semantic(app,store,ecommerce,candidates,user,app.state.models,warehouse,semantic_projector,semantic_access)
    from .harness_gateway import install_harness_gateway
    install_harness_gateway(app,user,store,harness_config,harness_transport,harness_principals)
    @app.get('/api/knowledge/{key}/ontology')
    def document_ontology_status(key:str,request:Request):
        return document_ontology.list(key,user(request))
    @app.post('/api/knowledge/{key}/ontology')
    def document_ontology_start(key:str,body:DocumentOntologyBody,request:Request):
        return document_ontology.enqueue(key,body.revision_id,user(request,{'admin','reviewer'}))
    @app.post('/api/document-ontology/runs/{key}/retry')
    def document_ontology_retry(key:str,request:Request):
        return document_ontology.retry(key,user(request,{'admin','reviewer'}))
    @app.get('/api/ontology/gmv-discovery')
    def gmv_discovery(request:Request):
        return ecommerce.discover_gmv(graph_access(request))
    @app.get('/api/ontology/candidates')
    def candidate_list(request:Request):
        actor=graph_access(request)
        return candidates.list(actor)
    candidates.metric_governance = app.state.metric_governance

    @app.get('/api/ontology/candidates/{candidate_id}/metric-handoff')
    def candidate_metric_handoff(candidate_id:str,request:Request):
        return candidates.metric_handoff(candidate_id,graph_access(request))

    @app.get('/api/ontology/candidates/{candidate_id}/source-tables')
    def candidate_source_tables(candidate_id:str,request:Request):
        return candidates.source_tables(candidate_id,graph_access(request))
    @app.get('/api/ontology/candidates/{candidate_id}/overview')
    def candidate_overview(candidate_id:str,request:Request):
        return candidates.overview(candidate_id,graph_access(request))
    @app.post('/api/ontology/candidates/import')
    def candidate_import(body:CandidateImport,request:Request):
        actor=user(request,{'admin','reviewer','agent'});graph_access(request)
        return candidates.import_document(body,actor)
    @app.get('/api/ontology/candidates/{candidate_id}/comparison')
    def candidate_comparison(candidate_id:str,request:Request):
        actor=graph_access(request)
        baseline=next(item for item in ecommerce.catalog(actor)['items'] if item['id']=='ec_gmv')
        return candidates.comparison(candidate_id,baseline)
    @app.post('/api/ontology/candidates/{candidate_id}/decision')
    def candidate_decision(candidate_id:str,body:CandidateDecision,request:Request):
        actor=user(request,{'admin','reviewer'});graph_access(request)
        return candidates.decide(candidate_id,body,actor)

    @app.get('/api/graph/status')
    def graph_status(request:Request):
        graph_access(request)
        if graph_reader is None: raise Problem('SPG 适配器尚未配置已验收快照。',503)
        return graph_reader.status()
    @app.get('/api/graph/nodes')
    def graph_nodes(request:Request,kind:str,search:str=Query('',max_length=200),page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=50),topic:str=Query('all',max_length=80)):
        graph_access(request)
        if graph_reader is None: raise Problem('SPG 适配器尚未配置已验收快照。',503)
        return graph_reader.nodes(kind,search,page,page_size,topic)
    @app.get('/api/graph/neighborhood')
    def graph_neighborhood(request:Request,kind:str,node_id:str=Query(max_length=2000),page:int=Query(1,ge=1),page_size:int=Query(6,ge=1,le=20),scope:Literal['all','business','mapping','evidence','governance']='all'):
        graph_access(request)
        if graph_reader is None: raise Problem('SPG 适配器尚未配置已验收快照。',503)
        return graph_reader.neighborhood(kind,node_id,page,page_size,scope)
    @app.get('/api/ontology/model')
    def ontology_model(request:Request):
        actor=user(request)
        ecommerce.authorize(actor)
        platform.definitions(actor)
        return read_model(ecommerce.root)
    @app.get('/api/ontology')
    def ontology(request:Request):
        actor=user(request);_,_,refs=platform.definitions(actor)
        nodes=[
            {'id':'order','label':'电商订单','kind':'交易对象','description':'用户在电商平台形成的交易对象；平台父子单与供应链根子单分别识别。','identity':'平台 + 订单标识'},
            {'id':'payment','label':'支付分笔','kind':'资金事实','description':'一次独立处理的支付组成部分。预付款请求不等于支付成功。','identity':'调用方 + 资方 + 支付流水'},
            {'id':'refund','label':'退款流水','kind':'资金事实','description':'一次实际退款事实；不能以售后申请或状态代替。','identity':'调用方 + 资方 + 退款流水'},
            {'id':'aftersale','label':'售后单','kind':'业务流程','description':'取消、退货、换货或退款处理过程；可以尚未形成退款。','identity':'业务系统 + 售后标识'},
            {'id':'shop','label':'店铺','kind':'业务主体','description':'按调用方、平台及店铺标识隔离；同名店铺不自动合并。','identity':'调用方 + 平台 + 店铺 ID'},
            {'id':'funder','label':'资方','kind':'资金参与方','description':'归档按资方 ID 与名称共同分组，不以名称代替身份。','identity':'来源系统 + 资方 ID'}]
        edges=[{'source':'order','target':'shop','label':'归属业务范围','constraint':'按完整业务身份区分'},
            {'source':'payment','target':'order','label':'关联订单','constraint':'关联不等于金额分摊'},
            {'source':'refund','target':'payment','label':'引用原支付','constraint':'缺失关联需显式标记'},
            {'source':'aftersale','target':'refund','label':'可能产生退款','constraint':'0..N；售后不等于资金流水'},
            {'source':'payment','target':'funder','label':'经由资方','constraint':'仅当前历史范围'}]
        return {'nodes':nodes,'edges':edges,'evidence_refs':refs,'mode':'类型与关系参考模型；不是业务实例图','status':'待业务负责人逐项确认'}
    dist=APP_ROOT/'frontend/dist'
    if (dist/'assets').is_dir():app.mount('/assets',StaticFiles(directory=dist/'assets'),name='assets')
    @app.get('/')
    def index():
        if not (dist/'index.html').exists():raise Problem('前端尚未构建。',503)
        return FileResponse(dist/'index.html')
    return app
