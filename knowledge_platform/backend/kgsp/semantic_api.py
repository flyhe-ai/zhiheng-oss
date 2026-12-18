"""Versioned semantic endpoints; authentication is shared with the existing application."""
from typing import Literal
from fastapi import Request,Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from .semantic_registry import SemanticRegistry


class Body(BaseModel):
    model_config=ConfigDict(extra='forbid')


class Prepare(Body):
    reason:str=Field(min_length=5,max_length=1000)


class Question(Body):
    question:str=Field(min_length=2,max_length=3000)
    release_id:str|None=Field(default=None,max_length=80)
    limit:int=Field(default=8,ge=1,le=20)


class Decision(Prepare):
    expected_hash:str=Field(min_length=64,max_length=64)


class Activation(Decision):
    expected_generation:int=Field(ge=0)


class EntityPrepare(Prepare):
    revision_id:str=Field(min_length=1,max_length=100)
    operation:Literal['online','offline']
    expected_generation:int=Field(ge=0,strict=True)


class EntityActivation(EntityPrepare):
    expected_hash:str=Field(pattern=r'^[0-9a-f]{64}$')


class ItemPrepare(EntityPrepare):
    operation:Literal['online','offline','update']


class ItemActivation(ItemPrepare):
    expected_hash:str=Field(pattern=r'^[0-9a-f]{64}$')


class Inquiry(Question):
    use_model:bool=False
    previous_id:str|None=Field(default=None,max_length=80)
    idempotency_key:str|None=Field(default=None,min_length=8,max_length=100)


class ChatSqlPreview(Body):
    question:str=Field(min_length=2,max_length=3000)
    conversation_id:str|None=Field(default=None,min_length=8,max_length=200)
    conversation_version:int|None=Field(default=None,ge=1,strict=True)
    request_id:str|None=Field(default=None,min_length=8,max_length=100)
    previous_id:str|None=Field(default=None,max_length=80)


class SemanticQuery(Body):
    metric_id:str=Field(max_length=80)
    start:str=Field(max_length=10)
    end:str=Field(max_length=10)
    partition:str=Field(max_length=10)
    release_id:str|None=Field(default=None,max_length=80)
    expected_plan_hash:str|None=Field(default=None,max_length=64)


class AccessToken(Body):
    name:str=Field(min_length=2,max_length=100)
    days:int=Field(default=30,ge=1,le=30)


class QualityRun(Body):
    idempotency_key:str=Field(min_length=8,max_length=100)
    expected_suite_hash:str=Field(min_length=64,max_length=64)
    use_model:bool=False


class WarehouseCheck(Body):
    tables:list[str]|None=Field(default=None,max_length=3)
    idempotency_key:str|None=Field(default=None,min_length=8,max_length=100)


def install_semantic(app,store,ecommerce,candidates,user,models,warehouse,projector=None,access=None):
    if projector is None:
        from .semantic_projection import SemanticProjector
        projector=SemanticProjector(store)
    registry=SemanticRegistry(store,ecommerce,candidates,projector)
    app.state.semantic=registry
    from .operations import install_operations
    install_operations(app,registry,user)
    from .governed_models import install_governed_models
    install_governed_models(app,registry,user)
    from .repository_ontology import install_repository_ontology
    install_repository_ontology(app,registry,models,user)
    from .metric_queries import install_metric_queries
    install_metric_queries(app,registry,warehouse,access,user)
    from .business_instances import install_instances
    install_instances(app,registry,warehouse,user)
    from .semantic_retrieval import SemanticRetrieval
    retrieval=SemanticRetrieval(registry)
    app.state.semantic_retrieval=retrieval
    from .semantic_development import install_semantic_development
    install_semantic_development(app,app.state.metric_queries,retrieval,user)
    from .bi_integration import install_bi
    install_bi(app,app.state.metric_queries,app.state.ingestion,app.state.semantic_development,user)
    from .metric_governance import install_metric_governance
    install_metric_governance(app,store,ecommerce,app.state.ingestion,user)
    from .metric_topics import install_metric_topics
    from .metric_reviews import install_metric_reviews
    ecommerce.metric_governance = app.state.metric_governance
    install_metric_topics(app,store,ecommerce.metric_governance,user)
    install_metric_reviews(app,store,ecommerce.metric_governance,app.state.metric_topics,user)
    ecommerce.metric_reviews = app.state.metric_reviews
    from .semantic_answers import SemanticAnswers
    answers=SemanticAnswers(registry,retrieval,models)
    answers.metric_governance=app.state.metric_governance
    app.state.semantic_answers=answers
    answers.metrics=app.state.metric_queries
    from .semantic_queries import SemanticQueries
    queries=SemanticQueries(registry,ecommerce)
    from .semantic_requirements import SemanticRequirements
    requirements=SemanticRequirements(registry,retrieval)
    from .semantic_quality import SemanticQuality
    quality=SemanticQuality(registry,retrieval,answers,requirements,queries)
    from .semantic_sources import SemanticSources
    sources=SemanticSources(registry,warehouse)
    app.state.development_runs.semantic=registry
    app.state.development_runs.retrieval=retrieval
    from .semantic_mcp import install_mcp
    install_mcp(app,user,registry,retrieval,answers,Question,Inquiry)
    prefix='/api/semantic/v1'

    @app.get(prefix+'/release-history')
    def activation_history(request:Request,before:int|None=Query(None,ge=1),limit:int=Query(20,ge=1,le=50)):
        from .release_history import release_history
        return release_history(registry,user(request),before,limit)

    @app.get(prefix+'/sources/checks')
    def source_checks(request:Request):return sources.latest_checks(user(request,{'admin','reviewer'}))

    @app.post(prefix+'/sources/checks')
    def source_check(request:Request):return sources.checks(user(request,{'admin','reviewer'}))

    @app.get(prefix+'/sources/checks/{key}')
    def source_check_detail(key:str,request:Request):return sources.check_detail(key,user(request,{'admin','reviewer'}))

    @app.get(prefix+'/evidence/metrics')
    def evidence_metrics(request:Request):return sources.metrics(user(request))

    @app.post(prefix+'/evidence/warehouse-checks')
    def evidence_warehouse(body:WarehouseCheck,request:Request):return sources.warehouse_check(user(request,{'admin','reviewer'}),body.tables,body.idempotency_key)

    @app.get(prefix+'/evidence/warehouse-checks')
    def evidence_warehouse_list(request:Request):return sources.warehouse_list(user(request,{'admin','reviewer'}))

    @app.get(prefix+'/evidence/warehouse-checks/{key}')
    def evidence_warehouse_detail(key:str,request:Request):return sources.warehouse_detail(key,user(request,{'admin','reviewer'}))

    @app.get(prefix+'/quality/suite')
    def quality_suite(request:Request):return quality.suite(user(request,{'admin','reviewer'}))

    @app.get(prefix+'/quality/runs')
    def quality_runs(request:Request):return quality.list(user(request,{'admin','reviewer'}))

    @app.get(prefix+'/quality/runs/{key}')
    def quality_run(key:str,request:Request):return quality.get(key,user(request,{'admin','reviewer'}))

    @app.post(prefix+'/quality/runs')
    def quality_create(body:QualityRun,request:Request):return quality.create(body,user(request,{'admin','reviewer'}))

    @app.get(prefix+'/status')
    def status(request:Request):return registry.status(user(request))

    @app.get(prefix+'/ontology/live-revisions')
    def live_revisions(request:Request):return registry.live_revisions(user(request))

    @app.get(prefix+'/releases')
    def releases(request:Request):return registry.releases(user(request))

    @app.post(prefix+'/releases')
    def prepare(body:Prepare,request:Request):return registry.prepare(user(request,{'admin','reviewer'}),body.reason)

    @app.get(prefix+'/ontology/revisions/{key}/release-state')
    def item_release_state(key:str,request:Request):
        return registry.item_release_state(user(request,{'admin','reviewer'}),key)

    @app.post(prefix+'/releases/prepare-item')
    def prepare_item(body:ItemPrepare,request:Request):
        return registry.prepare_entity(user(request,{'admin','reviewer'}),body.revision_id,body.operation,
                                       body.expected_generation,body.reason,all_kinds=True)

    @app.post(prefix+'/releases/{key}/activate-item')
    def activate_item(key:str,body:ItemActivation,request:Request):
        return registry.activate_entity(key,user(request,{'admin','reviewer'}),body.revision_id,body.operation,
                                        body.expected_generation,body.expected_hash,body.reason,all_kinds=True)

    @app.post(prefix+'/releases/prepare-entity')
    def prepare_entity(body:EntityPrepare,request:Request):
        return registry.prepare_entity(user(request,{'admin','reviewer'}),body.revision_id,body.operation,body.expected_generation,body.reason)

    @app.post(prefix+'/releases/{key}/activate-entity')
    def activate_entity(key:str,body:EntityActivation,request:Request):
        return registry.activate_entity(key,user(request,{'admin','reviewer'}),body.revision_id,body.operation,
                                        body.expected_generation,body.expected_hash,body.reason)

    @app.get(prefix+'/releases/{key}')
    def detail(key:str,request:Request):return registry.detail(key,user(request))

    @app.post(prefix+'/releases/{key}/approve')
    def approve(key:str,body:Decision,request:Request):
        return registry.approve(key,user(request,{'admin','reviewer'}),body.expected_hash,body.reason)

    @app.post(prefix+'/releases/{key}/project')
    def project(key:str,body:Decision,request:Request):
        return registry.project(key,user(request,{'admin','reviewer'}),body.expected_hash)

    @app.post(prefix+'/releases/{key}/activate')
    def activate(key:str,body:Activation,request:Request):
        return registry.activate(key,user(request,{'admin','reviewer'}),body.expected_hash,body.expected_generation,body.reason)

    @app.post(prefix+'/retrieve')
    def retrieve(body:Question,request:Request):
        return retrieval.retrieve(body.question,user(request),body.release_id,body.limit)

    def local_business_response(body, request, *, sql):
        from .chat_history import HistoryTurn
        from .chat_sql_preview import sql_draft
        from .chat_turn_requests import unconfirmed_turn
        from .kb.service import Problem
        from .semantic_registry import digest
        actor=user(request)
        if actor.get('credential_kind')!='cookie':raise Problem('请登录知衡后使用问业务。',403)
        if bool(body.conversation_id)!=bool(body.request_id) or (not body.request_id and (not sql or body.conversation_version is not None)):
            raise Problem('需要完整的会话标识和请求标识。',400)

        def ask(key=None):
            inquiry=Inquiry(question=body.question,previous_id=body.previous_id,idempotency_key=key)
            finalize=(lambda value,previous:sql_draft(value,previous,actor,app.state.metric_queries)) if sql else None
            return answers.ask(inquiry,actor,finalize=finalize)

        if not body.conversation_id:
            # Support standalone SQL drafts following /semantic/v1/ask. Managed
            # conversation answers must pass their conversation's lifecycle checks.
            if body.previous_id and store.one('''SELECT 1 FROM kp_chat_history_turns
                    WHERE actor_id=? AND answer_id=?''',(actor['id'],body.previous_id)):
                raise Problem('请在原会话中生成 SQL 草案。',409)
            return ask()

        history=app.state.chat_history
        version=history.claim_turn(actor['id'],body.conversation_id,body.request_id,body.conversation_version,
                                   allow_legacy=body.conversation_version is None)
        try:
            if body.previous_id:history.assert_answer(actor,body.conversation_id,body.previous_id)
            kind='sql' if sql else 'business'
            key=digest([body.conversation_id,body.request_id,kind])
            first=app.state.chat_turn_requests.reserve(actor['id'],body,version,kind,
                digest([body.question,body.previous_id]),semantic_key=key)
            if first:
                answer=ask(key)
            else:
                saved=store.one('SELECT id FROM kp_semantic_answers WHERE actor_id=? AND idempotency_key=?',
                                (actor['id'],key))
                if not saved:
                    raise unconfirmed_turn()
                answer=answers.get(saved['id'],actor)
                if answer['question']!=body.question or answer.get('previous_id')!=body.previous_id:
                    raise Problem('本轮问题或来源回答与已保存的记录不一致。',409)
            history.append(actor,HistoryTurn(conversation_id=body.conversation_id,conversation_version=version,request_id=body.request_id,
                question=body.question,answer_id=answer['id']))
            return answer
        finally:
            history.release_turn(actor['id'],body.conversation_id,body.request_id)

    @app.post('/api/chat/sql-preview')
    def chat_sql_preview(body:ChatSqlPreview,request:Request):
        return local_business_response(body,request,sql=True)

    @app.post('/api/chat/business-answer')
    def chat_business_answer(body:ChatSqlPreview,request:Request):
        return local_business_response(body,request,sql=False)

    @app.post(prefix+'/ask')
    def ask(body:Inquiry,request:Request):return answers.ask(body,user(request))

    @app.get(prefix+'/answers/{key}')
    def answer(key:str,request:Request):return answers.get(key,user(request))

    @app.post(prefix+'/query/preview')
    def preview(body:SemanticQuery,request:Request):return queries.preview(body,user(request))

    @app.post(prefix+'/query')
    def query(body:SemanticQuery,request:Request):return queries.enqueue(body,user(request,{'admin','reviewer'}))

    @app.get(prefix+'/runs/{key}')
    def run(key:str,request:Request):return queries.run(key,user(request))

    @app.post(prefix+'/requirements')
    def requirement(body:Question,request:Request):return requirements.assess(body.question,user(request),body.release_id)

    @app.get(prefix+'/requirements/{key}')
    def requirement_detail(key:str,request:Request):return requirements.get(key,user(request))

    @app.get(prefix+'/access-tokens')
    def access_tokens(request:Request):return access.list(user(request,{'admin'}))

    @app.post(prefix+'/access-tokens')
    def issue_token(body:AccessToken,request:Request):return access.issue(user(request,{'admin'}),body.name,body.days)

    @app.delete(prefix+'/access-tokens/{key}')
    def revoke_token(key:str,request:Request):return access.revoke(key,user(request,{'admin'}))

    @app.get(prefix+'/graph')
    def graph(request:Request,search:str=Query('',max_length=100),kind:str=Query('',max_length=30),page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=50)):
        return registry.graph(user(request),search,kind,page,page_size)

    @app.get(prefix+'/releases/{key}/exchange')
    def exchange(key:str,request:Request):
        import io,json,zipfile
        from .semantic_exchange import verify_files
        from .kb.service import Problem,encoded
        actor=user(request);detail=registry.detail(key,actor)
        if detail['filtered_by_access'] or not detail['projection']:raise Problem('交换包不完整或存在无权访问的依赖。',403)
        report=detail['projection']['exchange'];verify_files(report,store.home)
        out=io.BytesIO();folder=store.home/'semantic-exchange'/report['content_hash']
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            for name in ['semantic_model.yaml','ontology.yaml','mapping.yaml']:z.writestr(name,(folder/name).read_bytes())
            z.writestr('loss-report.json',encoded(report))
        return Response(out.getvalue(),media_type='application/zip',headers={'Content-Disposition':f'attachment; filename="{key}-ossie.zip"'})
