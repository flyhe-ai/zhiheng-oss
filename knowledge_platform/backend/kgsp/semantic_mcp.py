"""Stateless Streamable HTTP JSON subset, MCP 2025-03-26, read-only tools only."""
import json
import os
from fastapi import Request
from fastapi.responses import JSONResponse,Response
from pydantic import ValidationError
from .kb.service import Problem,encoded

PROTOCOL='2025-03-26'


def install_mcp(app,user,registry,retrieval,answers,Question,Inquiry):
    from .metric_queries import MetricRequest
    tools=[
        {'name':'semantic_status','description':'读取当前授权语义发布状态','inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
        {'name':'retrieve','description':'按授权发布召回对象、规则及来源证据','inputSchema':Question.model_json_schema()},
        {'name':'ask','description':'从当前授权事实回答口径问题；不调用模型或执行数仓','inputSchema':Question.model_json_schema()},
        {'name':'get_release','description':'读取语义发布内容；此工具不会发布或激活版本','inputSchema':{'type':'object','properties':{'release_id':{'type':'string','maxLength':80}},'required':['release_id'],'additionalProperties':False}},
    ]
    query_tools=[
        {'name':'preview_metrics','description':'预览当前版本及授权范围内的结构化指标查询；不执行数据查询','inputSchema':MetricRequest.model_json_schema()},
        {'name':'metric_receipt','description':'读取属于当前凭据的指标查询回执','inputSchema':{'type':'object','properties':{'run_id':{'type':'string','maxLength':80}},'required':['run_id'],'additionalProperties':False}},
    ]

    @app.api_route('/mcp',methods=['GET','DELETE'])
    def unavailable(request:Request):
        user(request)
        return Response(status_code=405,headers={'Allow':'POST'})

    @app.post('/mcp')
    async def mcp(request:Request):
        actor=user(request)
        pilot = (os.environ.get('ZHOSS_LIBRECHAT_BUSINESS_PILOT')=='1'
                 and actor.get('credential_kind')=='integration'
                 and actor.get('token_id')==os.environ.get('ZHOSS_LIBRECHAT_MCP_TOKEN_ID'))
        if pilot and (actor['scopes']!=['semantic:read'] or actor.get('policy') is not None or actor['role']!='admin'):
            raise Problem('试点令牌权限已变化。',403)
        if 'application/json' not in request.headers.get('content-type',''):return Response(status_code=415)
        accept=request.headers.get('accept','*/*')
        if 'application/json' not in accept and '*/*' not in accept:return Response(status_code=406)
        raw=bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw)>65536:return JSONResponse({'detail':'MCP 请求超出64KB限制。'},status_code=413)
        key=None
        def error(code,message,http=200):
            return JSONResponse({'jsonrpc':'2.0','id':key,'error':{'code':code,'message':message}},status_code=http)
        try:body=json.loads(raw)
        except (ValueError,RecursionError):return error(-32700,'无效JSON。',400)
        if not isinstance(body,dict) or body.get('jsonrpc')!='2.0':return error(-32600,'仅支持单条JSON-RPC请求。',400)
        key=body.get('id');method=body.get('method')
        if method=='notifications/initialized' and 'id' not in body:return Response(status_code=202)
        if not isinstance(key,(int,str)) or isinstance(key,bool) or not isinstance(method,str):return error(-32600,'请求ID或方法无效。',400)
        if method!='initialize' and request.headers.get('mcp-protocol-version',PROTOCOL)!=PROTOCOL:return error(-32600,'协议版本不受支持。',400)
        params=body.get('params',{})
        if not isinstance(params,dict):return error(-32602,'params必须为对象。')
        visible_tools=tools+(query_tools if (set(actor.get('scopes',[])) & {'metrics:preview','metrics:query'} or actor.get('credential_kind')!='integration' and actor['role'] in {'admin','reviewer'}) else [])
        if method=='initialize':
            result={'protocolVersion':PROTOCOL,'capabilities':{'tools':{'listChanged':False}},
                    'serverInfo':{'name':'zhiheng-semantic','version':'0.3.0'},
                    'instructions':'只读语义工具；参考定义不是已批准事实，不执行数仓或业务动作。'}
        elif method=='ping':result={}
        elif method=='tools/list':result={'tools':visible_tools}
        elif method=='tools/call':
            name=params.get('name');args=params.get('arguments',{})
            if name not in {t['name'] for t in visible_tools}:return error(-32601,'没有该授权工具。')
            if not isinstance(args,dict):return error(-32602,'工具参数无效。')
            try:
                if name=='semantic_status':
                    if args:return error(-32602,'status不接受参数。')
                    value=registry.status(actor)
                elif name=='retrieve':
                    q=Question.model_validate(args);value=retrieval.retrieve(q.question,actor,q.release_id,q.limit)
                elif name=='ask':
                    q=Question.model_validate(args);value=answers.ask(Inquiry(**q.model_dump(),use_model=False),actor)
                elif name=='preview_metrics':
                    q=MetricRequest.model_validate(args);value=app.state.metric_queries.preview(q,actor)
                elif name=='metric_receipt':
                    if set(args)!={'run_id'} or not isinstance(args['run_id'],str) or len(args['run_id'])>80:return error(-32602,'需要有效run_id。')
                    value=app.state.metric_queries.get(args['run_id'],actor)
                else:
                    if set(args)!={'release_id'} or not isinstance(args['release_id'],str) or len(args['release_id'])>80:
                        return error(-32602,'需要有效release_id。')
                    if pilot and registry.status(actor)['active_release']!=args['release_id']:
                        raise Problem('试点仅读取当前激活的语义版本。',409)
                    value=registry.detail(args['release_id'],actor)
                    if pilot and not value['published']:
                        raise Problem('发布版本已切换。',409)
                result={'content':[{'type':'text','text':encoded(value)}],'isError':False}
            except ValidationError:return error(-32602,'参数不符合语义服务契约。')
            except Problem as exc:result={'content':[{'type':'text','text':str(exc)}],'isError':True}
        else:return error(-32601,'未实现该方法。')
        return JSONResponse({'jsonrpc':'2.0','id':key,'result':result})
