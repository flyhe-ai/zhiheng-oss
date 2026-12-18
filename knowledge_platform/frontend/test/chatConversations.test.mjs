import test from 'node:test';
import assert from 'node:assert/strict';
import {ConversationWorkspace} from '../src/chatConversations.ts';

function fixture() {
  const records = new Map();
  const operations = new Map();
  const calls = [];
  let intercept;
  const json = (value, status = 200) => Response.json(value, {status});
  const fetcher = async (url, init = {}) => {
    const method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : {};
    calls.push({url, method, body});
    const reply = await intercept?.({url, method, body, records});
    if (reply) return reply;
    const base = '/api/chat/conversations';
    if (url === '/api/chat/capabilities') return json({business_harness:false});
    if (url.startsWith(base + '?')) {
      const state = new URL(url, 'http://test').searchParams.get('state');
      const items = [...records.values()].filter(row=>row.state === state).reverse();
      return json({items, limit:10, open_count:[...records.values()].filter(r=>r.state==='open').length, next_cursor:null});
    }
    if (url === base && method === 'POST') {
      if (!operations.has(body.operation_id)) {
        const id = 'conversation-' + (records.size + 1);
        const row = {conversation_id:id, title:'新会话', state:'open', version:1, updated_at:records.size + 1, messages:[]};
        records.set(id,row);
        operations.set(body.operation_id, row);
      }
      return json(operations.get(body.operation_id));
    }
    const [,id,action] = url.slice(base.length).split('/');
    const row = records.get(id);
    if (row && !action && method === 'GET') return json({...row,active_request_id:null});
    if (row && ['close','reopen'].includes(action)) {
      assert.equal(body.expected_version,row.version);
      row.state = action === 'close' ? 'closed' : 'open';
      row.version++;
      return json(row);
    }
    throw new Error('unexpected ' + method + ' ' + url);
  };
  return {records,calls,workspace:new ConversationWorkspace(fetcher),intercept(fn){intercept=fn;}};
}

test('空目录只读，显式新建、关闭与重开保留各自草稿，选中不写服务器', async () => {
  const {workspace, calls} = fixture();
  await workspace.start(null);
  assert.equal(workspace.getSnapshot().selected, null);
  assert.equal(calls.filter(x=>x.method==='POST').length, 0);
  const a = await workspace.create();
  workspace.setDraft('A 的草稿');
  const b = await workspace.create();
  workspace.setDraft('B 的草稿');
  await workspace.select(a.conversation_id);
  assert.equal(workspace.current().draft, 'A 的草稿');
  await workspace.close(a.conversation_id);
  assert.equal(workspace.getSnapshot().selected, b.conversation_id);
  assert.equal(workspace.current().draft, 'B 的草稿');
  await workspace.showClosed(true);
  assert.equal(workspace.getSnapshot().closed[0].conversation_id, a.conversation_id);
  await workspace.reopen(a.conversation_id);
  assert.equal(workspace.getSnapshot().selected, a.conversation_id);
  assert.equal(workspace.current().draft, 'A 的草稿');
  assert.equal(calls.filter(x=>x.method==='POST').length, 4);
  assert.equal(calls.filter(x=>x.method==='DELETE').length, 0);
  workspace.dispose();
});

test('A 等待时可在 B 提问，乱序结果及追问只属于各自来源，忙碌项可以切走', async () => {
  const {workspace, intercept, calls} = fixture();
  await workspace.start(null);
  const a = await workspace.create(), b = await workspace.create();
  const started = Promise.withResolvers(), release = Promise.withResolvers();
  intercept(async ({url, body, records}) => {
    if (url !== '/api/chat/business-answer') return;
    if (body.question === '先问 A') {started.resolve(); await release.promise;}
    const response = {id:'answer-' + body.question, answer:body.question + '的依据', facts:[], citations:[]};
    records.get(body.conversation_id).messages.push({id:body.request_id, question:body.question, response});
    return Response.json(response);
  });
  await workspace.select(a.conversation_id);
  workspace.setDraft('先问 A');
  const pending = workspace.send();
  await started.promise;
  await workspace.close(a.conversation_id);
  assert.match(workspace.getSnapshot().notice, /等待|正在处理/);
  await workspace.select(b.conversation_id);
  workspace.setDraft('后问 B');
  await workspace.send();
  workspace.setDraft('B 未发送');
  release.resolve();
  await pending;
  assert.equal(workspace.current().draft, 'B 未发送');
  assert.deepEqual(workspace.current().messages.map(m=>m.response.answer), ['后问 B的依据']);
  await workspace.select(a.conversation_id);
  assert.deepEqual(workspace.current().messages.map(m=>m.response.answer), ['先问 A的依据']);
  workspace.setDraft('再问 A');
  await workspace.send();
  const turns = calls.filter(x=>x.url==='/api/chat/business-answer').map(x=>x.body);
  assert.deepEqual(turns.map(t=>[t.conversation_id,t.previous_id,t.conversation_version]),
    [[a.conversation_id,null,1],[b.conversation_id,null,1],[a.conversation_id,'answer-先问 A',1]]);
  workspace.dispose();
});

test('普通查数的预览跨切换保留，批准绑定来源，刷新原回执只读', async () => {
  const {workspace, records, intercept, calls} = fixture();
  await workspace.start(null);
  const a = await workspace.create(), b = await workspace.create();
  const id = a.conversation_id;
  const request = {release_id:'sem-release',metric_ids:['ec_gmv']};
  const plan = {plan_hash:'plan',binding:{release_id:'sem-release'},request};
  const source = {id:'source-A',question:'查 GMV',response:{id:'verified-A',query_suggestion:{status:'ready',request}}};
  records.get(id).messages.push(source);
  const run = {id:'r001',state:'succeeded',plan};
  intercept(({url}) => {
    if (url.endsWith('/metrics/preview')) return Response.json(plan);
    if (url.endsWith('/metrics/approvals')) return Response.json({approval_token:'fixture'});
    if (url.endsWith('/metrics/runs')) {source.run=run; return Response.json(run);}
    if (url.endsWith('/runs/r001')) return Response.json(run);
  });
  await workspace.select(id);
  await workspace.preview(id,source.id);
  await workspace.select(b.conversation_id);
  assert.deepEqual(workspace.current().messages,[]);
  await workspace.select(id);
  assert.equal(workspace.current().messages[0].plan.plan_hash, 'plan');
  await workspace.execute(id,source.id);
  await workspace.refreshReceipt(id,source.id);
  const approval = calls.filter(c=>c.url.endsWith('/approvals'));
  const runs = calls.filter(c=>c.url.endsWith('/metrics/runs'));
  assert.equal(approval.length,1); assert.equal(runs.length,1);
  assert.deepEqual(approval[0].body,{...request,plan_hash:'plan',conversation_id:id,conversation_version:1,local_source_request_id:source.id});
  assert.equal(runs[0].body.conversation_id,id);
  assert.equal(runs[0].body.conversation_version,undefined);
  assert.equal(workspace.current().messages[0].run.id,'r001');
  assert.equal(calls.filter(c=>c.url==='/api/chat/turn').length,0);
  workspace.dispose();
});

test('Agent 流提前结束或网关无终态，核对历史后重试相同请求', async () => {
  for (const failure of ['truncated', 'gateway']) {
    const {workspace, intercept, calls} = fixture();
    const event = (frame) => 'data: '+JSON.stringify(frame)+'\n\n';
    let attempts = 0;
    intercept(({url, body}) => {
      if (url === '/api/chat/capabilities') return Response.json({business_harness:true});
      if (url !== '/api/chat/turn') return;
      const start = event({type:'start', request_id:body.request_id, sequence:0});
      const headers = {'Content-Type':'text/event-stream'};
      if (++attempts === 1) {
        return failure === 'truncated' ? new Response(start, {headers}) : new Response('', {status:502});
      }
      const completed = event({type:'completed', request_id:body.request_id, sequence:1,
        answer:'依据已确认', grounding:{id:'answer-1', facts:[], citations:[]}});
      return new Response(start+completed, {headers});
    });
    await workspace.start(null);
    const {conversation_id:id} = await workspace.create();
    workspace.setDraft('GMV 怎么计算？');
    await workspace.send();
    const failed = workspace.current().messages[0];
    assert.ok(failed.error);
    assert.equal(workspace.canRetry(id,failed.id),true, failure);
    const before = calls.length;
    await workspace.retrySend(id,failed.id);
    assert.equal(calls[before].url,'/api/chat/conversations/'+id);
    const requests = calls.filter(c=>c.url==='/api/chat/turn');
    assert.equal(requests.length,2);
    assert.deepEqual(requests[1].body,requests[0].body);
    assert.equal(workspace.current().messages[0].response.answer,'依据已确认');
    workspace.dispose();
  }
});

test('新建已受理但连接中断，重试沿用原 operation_id 并找回首页草稿', async () => {
  const {workspace,intercept,calls,records} = fixture();
  await workspace.start(null);
  workspace.setDraft('首页尚未发送的问题');
  let key;
  intercept(({url,method,body})=>{
    if (url !== '/api/chat/conversations' || method !== 'POST') return;
    if (!key) {
      key=body.operation_id;
      records.set('created-on-server',{conversation_id:'created-on-server',title:'新会话',state:'open',version:1,updated_at:1,messages:[]});
      throw new TypeError('connection lost');
    }
    assert.equal(body.operation_id,key);
    return Response.json(records.get('created-on-server'));
  });
  assert.equal(await workspace.create(),null);
  assert.equal(workspace.getSnapshot().retryOperation,true);
  assert.equal(workspace.current().draft,'首页尚未发送的问题');
  await workspace.retryChange();
  assert.equal(workspace.getSnapshot().selected,'created-on-server');
  assert.equal(workspace.current().draft,'首页尚未发送的问题');
  assert.equal(calls.filter(c=>c.url==='/api/chat/business-answer').length,0);
  workspace.dispose();
});

test('十个会话同时在途，九个倒序成功和一个限流各归原轮，打开数量保持十个', async () => {
  const {workspace, intercept, calls} = fixture();
  await workspace.start(null);
  const rows = [];
  for (let i=0; i<10; i++) rows.push(await workspace.create());
  assert.equal(await workspace.create(),null);
  assert.match(workspace.getSnapshot().notice,/10/);
  const pending = new Map(), gates = new Map(rows.map(row=>[row.conversation_id,Promise.withResolvers()]));
  intercept(async ({url,body,records})=>{
    if (url !== '/api/chat/business-answer') return;
    await gates.get(body.conversation_id).promise;
    if (body.question === '问题 4') return Response.json({detail:'请稍后再试。'},{status:429});
    const response={id:'answer-'+body.request_id,answer:body.question+'的回答'};
    records.get(body.conversation_id).messages.push({id:body.request_id,question:body.question,response});
    return Response.json(response);
  });
  for (const [i,row] of rows.entries()) {
    await workspace.select(row.conversation_id);
    workspace.setDraft('问题 '+i);
    pending.set(row.conversation_id,workspace.send());
  }
  assert.equal(calls.filter(x=>x.url==='/api/chat/business-answer').length,10);
  assert.ok(rows.every(row=>workspace.isBusy(row.conversation_id)));
  for (const row of [...rows].reverse()) {
    gates.get(row.conversation_id).resolve();
    await pending.get(row.conversation_id);
  }
  for (const [i,row] of rows.entries()) {
    await workspace.select(row.conversation_id);
    const messages=workspace.current().messages;
    assert.equal(messages.length,1);
    assert.equal(messages[0].question,'问题 '+i);
    if (i===4) assert.equal(messages[0].error,'请稍后再试。');
    else assert.equal(messages[0].response.answer,'问题 '+i+'的回答');
    assert.equal(workspace.isBusy(row.conversation_id),false);
  }
  assert.equal(workspace.getSnapshot().open.length,10);
  workspace.dispose();
});

test('切换后迟到的详情不会覆盖同 ID 重开后重新核验的记录', async () => {
  const {workspace, intercept, records} = fixture();
  await workspace.start(null);
  const a=await workspace.create(), b=await workspace.create();
  const delayed=Promise.withResolvers();
  let hold=true;
  intercept(({url,method})=>{
    if (hold && method==='GET' && url.endsWith('/'+a.conversation_id)) {
      hold=false;
      const stale={...records.get(a.conversation_id),messages:[{id:'old-question',question:'旧问句',response:{answer:'旧依据'}}]};
      return delayed.promise.then(()=>Response.json(stale));
    }
  });
  const old=workspace.select(a.conversation_id);
  await workspace.select(b.conversation_id);
  await workspace.close(a.conversation_id);
  await workspace.showClosed(true);
  records.get(a.conversation_id).messages=[{id:'new-question',question:'新问句',error:'回答依据或访问权限已失效'}];
  await workspace.reopen(a.conversation_id);
  delayed.resolve();
  await old;
  assert.deepEqual(workspace.current().messages,[{id:'new-question',question:'新问句',error:'回答依据或访问权限已失效'}]);
  workspace.dispose();
});

test('发送响应未知时先读取详情，显式重试沿用同一请求、版本和上下文', async () => {
  const {workspace,intercept,calls} = fixture();
  await workspace.start(null);
  workspace.setDraft('这是首页首问');
  let attempts=0;
  intercept(({url,body,records})=>{
    if (url!=='/api/chat/business-answer') return;
    if (++attempts===1) throw new TypeError('connection lost');
    const response={id:'verified',answer:'已核实'};
    records.get(body.conversation_id).messages.push({id:body.request_id,question:body.question,response});
    return Response.json(response);
  });
  await workspace.send();
  const {selected}=workspace.getSnapshot();
  const {id}=workspace.current().messages[0];
  assert.ok(workspace.canRetry(selected,id));
  await workspace.retrySend(selected,id);
  const turns=calls.filter(call=>call.url==='/api/chat/business-answer');
  assert.equal(turns.length,2);
  assert.deepEqual(turns[0].body,turns[1].body);
  assert.equal(workspace.current().messages.length,1);
  assert.equal(workspace.current().messages[0].response.answer,'已核实');
  workspace.dispose();
});

test('退出账号后，迟到的批准响应不会继续入队', async () => {
  const {workspace,records,intercept,calls}=fixture();
  await workspace.start(null);
  const {conversation_id:id}=await workspace.create();
  const request={release_id:'approved-release'};
  records.get(id).messages.push({id:'source-id',question:'查数',response:{id:'verified',query_suggestion:{status:'ready',request}}});
  const signed=Promise.withResolvers(), release=Promise.withResolvers();
  intercept(async({url})=>{
    if (url.endsWith('/preview')) return Response.json({binding:{release_id:'approved-release'},plan_hash:'p'});
    if (url.endsWith('/approvals')) {signed.resolve();await release.promise;return Response.json({approval_token:'fixture'});}
  });
  await workspace.select(id);
  await workspace.preview(id,'source-id');
  const task=workspace.execute(id,'source-id');
  await signed.promise;
  workspace.dispose();
  release.resolve();await task;
  assert.equal(workspace.getSnapshot().selected,null);
  assert.equal(calls.filter(c=>c.url.endsWith('/runs')).length,0);
});

test('另一个标签页通知目录刷新时，显式新建仍选中刚创建的会话', async () => {
  const {workspace,intercept}=fixture();
  await workspace.start(null);
  const first=await workspace.create();
  const began=Promise.withResolvers(), release=Promise.withResolvers();
  let hold=true;
  intercept(async({url,records})=>{
    if (hold && url.endsWith('?state=open') && records.size===2) {
      hold=false; began.resolve();
      await release.promise;
      return Response.json({items:[...records.values()],open_count:2,limit:10,next_cursor:null});
    }
  });
  const creating=workspace.create();
  await began.promise;
  await workspace.refresh();
  release.resolve();
  const second=await creating;
  assert.notEqual(first.conversation_id,second.conversation_id);
  assert.equal(workspace.getSnapshot().selected,second.conversation_id);
  workspace.dispose();
});
