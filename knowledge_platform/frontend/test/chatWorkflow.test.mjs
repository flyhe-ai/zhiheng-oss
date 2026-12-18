import test from 'node:test';
import assert from 'node:assert/strict';
import {searchKnowledge,previewChatQuery,chatQueryApprovalRequest,chatQueryRequest,chatInitialPage} from '../src/chatWorkflow.ts';

test('单账号试点将 GMV 数值与快照补充交给同一 Agent',async()=>{
  const {usesBusinessHarness}=await import('../src/chatWorkflow.ts');
  const prior={harness:true,response:{query_suggestion:{request:{metric_ids:['ec_gmv']}}}};
  assert.equal(usesBusinessHarness(true,'昨天 GMV 是多少？'),true);
  assert.equal(usesBusinessHarness(true,'快照 2026-11-11',prior),true);
  assert.equal(usesBusinessHarness(true,'快照 2026-11-11',{...prior,harness:false}),false);
  assert.equal(usesBusinessHarness(false,'昨天 GMV 是多少？'),false);
  assert.equal(usesBusinessHarness(true,'昨天退款成功金额是多少？',prior),false);
  assert.equal(usesBusinessHarness(true,'昨天的 GMV 和退款金额是多少？'),false);
  assert.equal(usesBusinessHarness(true,'生成 GMV 的 SQL',prior),false);
});

const capture = () => {
  const calls=[];
  return {calls,request:async (...args)=>{calls.push(args);return {id:'response',items:[]};}};
};
test('整理知识只检索资料，不开启业务对话或执行查询',async()=>{
  const io=capture();
  await assert.rejects(()=>searchKnowledge(io.request,' '));
  await searchKnowledge(io.request,'订单 & 退款');
  assert.deepEqual(io.calls,[['/api/knowledge?q='+encodeURIComponent('订单 & 退款'),'GET']]);
});
test('缺日期或口径不能绕过规划门禁',async()=>{
  const io=capture();
  await assert.rejects(()=>previewChatQuery(io.request,{status:'needs_clarification',request:{}}));
  assert.equal(io.calls.length,0);
});
test('预览只发送查询契约，执行必须另有固定计划摘要',async()=>{
  const io=capture();const request={metric_ids:['ec_gmv'],dimension_ids:[],start:'2026-11-10',end:'2026-11-10',partition:'2026-11-11',release_id:'sem_test'};
  await previewChatQuery(io.request,{status:'ready',request});
  assert.deepEqual(io.calls,[['/api/semantic/v1/metrics/preview','POST',request]]);
  assert.throws(()=>chatQueryRequest(request,null,'query-0001'));
  assert.deepEqual(chatQueryRequest(request,{plan_hash:'known-hash',binding:{release_id:'sem_test'}},'query-0001'),
    {...request,expected_plan_hash:'known-hash',idempotency_key:'query-0001'});
  assert.throws(()=>chatQueryRequest(request,{plan_hash:'old-hash',binding:{release_id:'another'}},'query-0001'));
});
test('一次性批准绑定当前语义版本、计划摘要与对话标识',()=>{
  const request={metric_ids:['ec_gmv'],dimension_ids:[],start:'2026-11-10',end:'2026-11-10',partition:'2026-11-11',release_id:'sem_test'};
  const plan={plan_hash:'known-hash',binding:{release_id:'sem_test'}};
  assert.deepEqual(chatQueryApprovalRequest(request,plan,'conversation-0001'),{...request,plan_hash:'known-hash',conversation_id:'conversation-0001'});
  assert.throws(()=>chatQueryApprovalRequest(request,{...plan,binding:{release_id:'stale'}},'conversation-0001'));
  assert.throws(()=>chatQueryApprovalRequest(request,plan,''));
});
test('同一问题同一预览的执行键跨刷新相同，另一轮或重新编译的计划另行批准',async()=>{
  const {chatExecutionKey}=await import('../src/chatWorkflow.ts');
  const one=await chatExecutionKey('request-original','a'.repeat(64));
  assert.equal(one,await chatExecutionKey('request-original','a'.repeat(64)));
  assert.match(one,/^chat-[0-9a-f]{64}$/);
  assert.notEqual(one,await chatExecutionKey('request-next','a'.repeat(64)));
  assert.notEqual(one,await chatExecutionKey('request-original','b'.repeat(64)));
});
test('两个会话可分别执行同一来源请求和计划，每个会话的重试沿用原键', async () => {
  const {chatExecutionKey} = await import('../src/chatWorkflow.ts');
  const key = (conversation) => chatExecutionKey('same-request', 'same-plan', conversation);
  const first = await key('conversation-A');
  assert.notEqual(first, await key('conversation-B'));
  assert.notEqual(first, await key(undefined));
  assert.equal(first, await key('conversation-A'));
});
test('新聊天传当前会话版本及各自的批准来源，既有工作台和入队请求保持原契约', async () => {
  const request = {release_id:'sem_test', metric_ids:['ec_gmv']};
  const plan = {plan_hash:'original', binding:{release_id:'sem_test'}};
  const legacy = {...request, plan_hash:'original', conversation_id:'conversation-A'};
  for (const [harness, field] of [[true, 'source_request_id'], [false, 'local_source_request_id']]) {
    const turn = {id:'question-A', question:'GMV', response:{id:'answer-A'}, harness};
    assert.deepEqual(chatQueryApprovalRequest(request, plan, 'conversation-A', 3, turn),
      {...legacy, conversation_version:3, [field]:'question-A'});
  }
  assert.deepEqual(chatQueryApprovalRequest(request, plan, 'conversation-A', 3),
    {...legacy, conversation_version:3});
  assert.deepEqual(chatQueryApprovalRequest(request, plan, 'conversation-A'), legacy);
  assert.deepEqual(chatQueryRequest(request, plan, 'key-A'), {...request, expected_plan_hash:'original', idempotency_key:'key-A'});
  const io = capture();
  const {submitSqlDraft, submitBusinessTurn, submitQueryReceipt} = await import('../src/chatWorkflow.ts');
  await submitSqlDraft(io.request, '生成 SQL', 'answer-A', 'conversation-A', 'question-B', 3);
  assert.equal(io.calls[0][2].conversation_version, 3);
  const sent = [];
  const stream = async (_url, options) => {
    const body = JSON.parse(options.body);
    sent.push(body);
    return new Response(streamFrame('start',body.request_id,0) + streamFrame('completed',body.request_id,1,
      {answer:'已核实',grounding:{facts:[],citations:[],receipt_run_id:'run-A',source_request_id:'question-A'}}),
      {headers:{'content-type':'text/event-stream'}});
  };
  await submitBusinessTurn(stream, 'conversation-A', 'question-B', '继续问', 3);
  await submitQueryReceipt(stream, 'conversation-A', 'question-A', 'run-A', 3);
  assert.deepEqual(sent.map(row=>[row.request_id, row.conversation_version]), [['question-B',3],['receipt-run-A',3]]);
});
test('首页和未知地址打开对话，工作台及其管理链接可直接打开', () => {
  assert.equal(chatInitialPage(''), 'chat');
  assert.equal(chatInitialPage('#unrecognized'), 'chat');
  for (const hash of ['#workbench', '#metric-governance', '#metric-governance?topic=gmv&candidate=mgi_a', '#metric-sources',
    '#governed-metrics', '#metric-examples?metric_id=ec_gmv', '#semantic-management', '#ontology-releases', '#sources']) {
    assert.equal(chatInitialPage(hash), 'semantic', hash);
  }
});

test('结构化对象转成可读摘要，截断的JSON不直接铺满对话',async()=>{
  const {chatFactSummary}=await import('../src/chatWorkflow.ts');
  assert.equal(chatFactSummary('GMV：金额汇总'), 'GMV：金额汇总');
  assert.equal(chatFactSummary('订单商品：{"label":"订单商品","grain":"one_row_per_order_sku","attributes":[{"label":"金额"},{"field":"sku_no"}]}'), '订单商品 · 粒度：one_row_per_order_sku · 属性：金额、sku_no');
  assert.equal(chatFactSummary('订单：{"attributes":['),'订单：结构化定义，展开原始事实查看。');
});

test('查询结果展开服务端维度与指标映射，金额字符串和NULL不变',async()=>{
 const {chatResultRows}=await import('../src/chatWorkflow.ts');
 assert.deepEqual(chatResultRows([{business_date:'2026-11-10',dimensions:{tenant:'t1'},metrics:{ec_gmv:'120.00',refund:null}}]),[{business_date:'2026-11-10',tenant:'t1',ec_gmv:'120.00',refund:null}]);
});

const streamFrame=(type,request_id,sequence,value={})=>'data: '+JSON.stringify({type,request_id,sequence,...value})+'\n\n';
const verified={answer:'已核实答案',grounding:{release_id:'release-1',status:'answered',facts:[],citations:[],answer:'已核实答案'}};
test('整理已执行的 GMV 回执携带原始会话引用，重复读取复用同一个后续请求',async()=>{
  const {submitQueryReceipt}=await import('../src/chatWorkflow.ts');
  const requests=[];
  let returnedRun='mq_fixture',returnedSource='request-original';
  const fetcher=async(url,options)=>{
    const body=JSON.parse(options.body);
    requests.push([url,body]);
    const frames=streamFrame('start',body.request_id,0)+streamFrame('completed',body.request_id,1,{
      answer:'按回执核对',grounding:{receipt_run_id:returnedRun,source_request_id:returnedSource,facts:[],citations:[]}
    });
    return new Response(frames,{headers:{'Content-Type':'text/event-stream'}});
  };
  for(let i=0;i<2;i++)assert.equal((await submitQueryReceipt(fetcher,'conversation-1','request-original','mq_fixture')).answer,'按回执核对');
  assert.deepEqual(requests[0],requests[1]);
  assert.deepEqual(requests[0],['/api/chat/turn',{conversation_id:'conversation-1',request_id:'receipt-mq_fixture',
    question:'请根据本次 GMV 查询回执说明结果和口径。',receipt_run_id:'mq_fixture',source_request_id:'request-original'}]);
  returnedRun='mq_other';
  await assert.rejects(()=>submitQueryReceipt(fetcher,'conversation-1','request-original','mq_fixture'));
  returnedRun='mq_fixture';returnedSource='other-source';
  await assert.rejects(()=>submitQueryReceipt(fetcher,'conversation-1','request-original','mq_fixture'));
});
test('重新打开当前会话沿用已执行查询的原计划并展示原回执',async()=>{
  const {restoreBusinessConversation}=await import('../src/chatWorkflow.ts');
  const plan={plan_hash:'plan-fixture'},run={id:'mq_fixture',state:'succeeded',plan};
  const source={id:'request-original',question:'GMV 是多少？',harness:true,response:{id:'answer-fixture'}};
  const saved=restoreBusinessConversation({conversation_id:'conversation-1',messages:[
    {...source,run,receiptSummary:'使用已批准计划的回执。'}, {...source,id:'request-new'}
  ]});
  assert.equal(saved.messages[0].executionStarted,true);
  assert.deepEqual(saved.messages[0].plan,plan);
  assert.equal(saved.messages[0].receiptSummary,'使用已批准计划的回执。');
  assert.equal(saved.messages[1].executionStarted,undefined);
});
test('问业务按实际网关线路接收唯一终态，追问沿用对话标识',async()=>{
  const {submitBusinessTurn}=await import('../src/chatWorkflow.ts');const calls=[];
  const fetcher=async(url,options)=>{const body=JSON.parse(options.body);calls.push(body);const id=body.request_id;
    const bytes=new TextEncoder().encode((streamFrame('start',id,0)+streamFrame('delta',id,1,{text:'未核实'})+streamFrame('completed',id,2,verified)).replaceAll('\n','\r\n'));
    return new Response(new ReadableStream({start(ctrl){for(const byte of bytes)ctrl.enqueue(Uint8Array.of(byte));ctrl.close()}}),{headers:{'Content-Type':'text/event-stream'}})};
  for(const id of ['request001','request002']) assert.equal((await submitBusinessTurn(fetcher,'conversation-1',id,'继续问')).answer,'已核实答案');
  assert.deepEqual(calls.map(x=>[x.conversation_id,x.request_id]),[['conversation-1','request001'],['conversation-1','request002']]);
});
test('能力接口不可用或未启用时保留原问业务入口',async()=>{
 const {businessHarnessAvailable}=await import('../src/chatWorkflow.ts');assert.equal(await businessHarnessAvailable(async()=>({business_harness:true})),true);assert.equal(await businessHarnessAvailable(async()=>({business_harness:false})),false);assert.equal(await businessHarnessAvailable(async()=>{throw new Error('不可用')}),false);
});
test('断流、取消、序号错乱、异请求或重复终态均不交付答案',async()=>{
 const {submitBusinessTurn}=await import('../src/chatWorkflow.ts');const start=streamFrame('start','r',0),ok=streamFrame('completed','r',1,verified);
 for(const rest of [streamFrame('delta','r',1,{text:'未核实'}),streamFrame('cancelled','r',1),streamFrame('error','r',1,{message:'网关失败'}),streamFrame('completed','other',1,verified),streamFrame('completed','r',2,verified),streamFrame('completed','r',1,{answer:'缺依据'}),ok+streamFrame('completed','r',2,verified),ok.trimEnd()]){
   await assert.rejects(()=>submitBusinessTurn(async()=>new Response(start+rest,{headers:{'Content-Type':'text/event-stream'}}),'c','r','问题'));
 }
});

test('业务对话把生成SQL及日期补充路由到受治理预览并沿用当前对话',async()=>{
 const {isSqlDraftRequest,submitSqlDraft,restoreBusinessConversation}=await import('../src/chatWorkflow.ts');
 assert.equal(isSqlDraftRequest('生成sql',null),true);
 assert.equal(isSqlDraftRequest('业务日2026-11-10，快照2026-11-11',{sql_preview:{status:'needs_clarification'}}),true);
 assert.equal(isSqlDraftRequest('GMV怎么计算',null),false);
 const io=capture();
 await submitSqlDraft(io.request,'生成sql','answer-1','conversation-1','request-123');
 assert.deepEqual(io.calls,[['/api/chat/sql-preview','POST',{question:'生成sql',previous_id:'answer-1',conversation_id:'conversation-1',request_id:'request-123'}]]);
 const restored=restoreBusinessConversation({conversation_id:'conversation-1',messages:[{id:'request-123',question:'生成sql',response:{id:'answer-1',sql_preview:{queries:[{sql:'SELECT 1'}]}}}]});
 assert.equal(restored.conversationId,'conversation-1');
 assert.equal(restored.messages[0].response.sql_preview.queries[0].sql,'SELECT 1');
 assert.equal(restoreBusinessConversation({conversation_id:null,messages:[]}),null);
});

test('修复前误命中开发草案的生成SQL保留原文，但不会作为下一次SQL的指标依据',async()=>{
 const {sqlContextId}=await import('../src/chatWorkflow.ts');const rows=[{question:'GMV怎么计算？',response:{id:'gmv',facts:[{maturity:'confirmed'}]}},{question:'生成sql',response:{id:'wrong',facts:[{record_id:'action:warehouse_development',maturity:'reference'}]}}];
 assert.equal(sqlContextId(rows),'gmv');assert.equal(sqlContextId([...rows,{question:'退款口径',error:'不可用'}]),null);
});

test('统一聊天入口按提问意图分流口径解释、指标查数和SQL预览',async()=>{
 const {chatRequestKind}=await import('../src/chatWorkflow.ts');
 assert.equal(chatRequestKind('GMV怎么计算？'), 'business');
 assert.equal(chatRequestKind('昨天有效订单量是多少？'), 'data');
 assert.equal(chatRequestKind('2026-11-10的GMV是多少，快照2026-11-11'),'data');
 assert.equal(chatRequestKind('生成sql',{sql_preview:{queries:[]}}),'sql');
 assert.equal(chatRequestKind('业务日期2026-11-10，快照2026-11-11',{sql_preview:{queries:[]}}),'sql');
 assert.equal(chatRequestKind('退款金额口径是什么？'),'business');
 assert.equal(chatRequestKind('查一下 GMV'),'data');
 assert.equal(chatRequestKind('快照 2026-11-11',{query_suggestion:{}}),'data');
 assert.equal(chatRequestKind('昨天的退款金额是多少？',{sql_preview:{}}),'data');
 assert.equal(chatRequestKind('快照字段是哪个字段？',{sql_preview:{}}),'business');
});
