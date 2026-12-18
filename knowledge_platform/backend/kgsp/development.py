"""Requirement-to-evidence development workflow; simulation never writes warehouse data."""
from pydantic import BaseModel,ConfigDict,SecretStr,Field
from fastapi import Request
from .candidate_overview import entity_overview, native_preview
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse
from .model_service import ModelService
from .development_runs import DevelopmentRuns, auto_ontology_enabled
from .kb.service import Problem


class ModelConfig(BaseModel):
    model_config=ConfigDict(extra='forbid')
    base_url:str
    model:str
    api_key:SecretStr


class Assessment(BaseModel):
    model_config=ConfigDict(extra='forbid')
    requirement:str=Field(min_length=5,max_length=3000)
    source_tables:list[str]=Field(default_factory=list,max_length=10)
    excluded_tables:list[str]=Field(default_factory=list,max_length=10)


class Requirement(Assessment):
    start:str=Field(max_length=10)
    end:str=Field(max_length=10)
    partition:str=Field(max_length=10)
    idempotency_key:str=Field(min_length=8,max_length=100)


class WarehouseRetry(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_started:float=Field(gt=0,allow_inf_nan=False)


def install_development(app,store,ecommerce,candidates,user,allow_local=False,model_keyring=None,warehouse=None):
    models=ModelService(allow_local,store.home,model_keyring)
    app.state.models=models
    runs=DevelopmentRuns(store,ecommerce,candidates,models)
    app.state.development_runs=runs

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request,exc):
        if request.url.path=='/api/development/model' or request.url.path.startswith('/api/ingestion'):
            return JSONResponse({'detail':'配置或请求格式无效，请核查来源、地址及凭据字段。'},status_code=422)
        return await request_validation_exception_handler(request,exc)

    @app.get('/api/development/model')
    def model_status(request:Request):
        ecommerce.authorize(user(request))
        return models.status() | {'auto_ontology_enabled':auto_ontology_enabled()}

    @app.post('/api/development/model')
    def model_config(body:ModelConfig,request:Request):
        ecommerce.authorize(user(request,{'admin'}))
        return models.configure(body.base_url,body.model,body.api_key.get_secret_value()) | {'auto_ontology_enabled':auto_ontology_enabled()}

    @app.delete('/api/development/model')
    def model_clear(request:Request):
        ecommerce.authorize(user(request,{'admin'}))
        return models.clear() | {'auto_ontology_enabled':auto_ontology_enabled()}

    def actor(request,write=False):
        value=user(request,{'admin','reviewer','agent'} if write else None)
        ecommerce.authorize(value)
        return value

    @app.post('/api/development/assess')
    def requirement_assess(body:Assessment,request:Request):
        return runs.assess(body,actor(request))

    @app.get('/api/development/runs')
    def run_list(request:Request):return runs.list(actor(request))

    @app.post('/api/development/runs')
    def run_create(body:Requirement,request:Request):return runs.create(body,actor(request,True))

    @app.get('/api/development/runs/{key}')
    def run_detail(key:str,request:Request):return runs.get(key,actor(request))

    @app.get('/api/development/runs/{key}/ontology-overview')
    def run_ontology_overview(key:str,entity:str,request:Request):
        current_actor=actor(request)
        run=runs.get(key,current_actor)
        if run['state']=='candidate_registered':
            batch_id=(run.get('candidate_batch') or {}).get('id')
            row=store.one("SELECT id FROM ontology_candidates WHERE batch_id=? AND kind='term' AND semantic_id=?",(batch_id,entity))
            if not row:raise Problem('当前实体没有可读取的登记记录。',404)
            return candidates.overview(row['id'],current_actor)
        document=run.get('ontology')
        if not document:
            raise Problem('本次开发尚无本体抽取结果。',404)
        records=native_preview(document,'Auto Ontology · 开发记录',key)
        item=next((row for row in records if row['kind']=='term' and row['semantic_id']==entity),None)
        if not item:
            raise Problem('本次开发没有该实体。',404)
        return entity_overview(item,records,document)

    @app.post('/api/development/runs/{key}/generate')
    def run_generate(key:str,request:Request):return runs.generate(key,actor(request,True))

    @app.post('/api/development/runs/{key}/validate')
    def run_validate(key:str,request:Request):return runs.verify(key,actor(request,True))

    @app.post('/api/development/runs/{key}/warehouse-validate')
    def run_warehouse_validate(key:str,request:Request):
        from .development_runs import fingerprint
        from .development_warehouse import reconcile
        return reconcile(runs,warehouse,key,actor(request,True),
                         lambda r:fingerprint({k:r[k] for k in ['plan','ontology','context','request']}))

    @app.post('/api/development/runs/{key}/warehouse-retry')
    def run_warehouse_retry(key:str,body:WarehouseRetry,request:Request):
        from .development_runs import fingerprint
        from .development_warehouse import reconcile
        return reconcile(runs,warehouse,key,actor(request,True),
                         lambda r:fingerprint({k:r[k] for k in ['plan','ontology','context','request']}),
                         expected_started=body.expected_started)

    @app.post('/api/development/runs/{key}/candidates')
    def run_candidates(key:str,request:Request):return runs.register(key,actor(request,True))
