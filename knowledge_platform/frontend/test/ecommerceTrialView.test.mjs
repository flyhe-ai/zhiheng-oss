import test from 'node:test';
import assert from 'node:assert/strict';
import {catalogFamilyNodes,metricCatalogView} from '../src/metricCatalogView.ts';
import {bindTrialPreview,displayHour,readTrialBinding,trialElapsed,trialRequest,verifyTrialReceipt} from '../src/ecommerceTrialView.ts';

const nodes=[
  {id:'ec_gmv',label:'电商GMV',kind:'atomic',window:'range'},
  {id:'ec_gmv_selected_day',label:'单日GMV',kind:'derived',window:'single_day'},
  {id:'ec_gmv_daily',label:'GMV日分布',kind:'derived',window:'range'},
  {id:'ec_gmv_hourly',label:'分小时GMV',kind:'derived',window:'single_day'},
  {id:'ec_gmv_day_change_rate',label:'GMV日环比增长率',kind:'composite',window:'single_day'},
];
const dates={start:'2026-03-01',end:'2026-03-04',partition:'2026-03-05'};
const request=trialRequest(nodes[3].id,'single_day',dates);
const plan={metric_id:nodes[3].id,request,can_trial:true,content_hash:'a'.repeat(64),plan_hash:'b'.repeat(64),sql:'SELECT 1'};

test('来源和已治理指标的试算深链、预览和回执绑定同一版本',()=>{
  const source={id:'mgi_exact',content_hash:'c'.repeat(64)};
  const approved={...source,standard_id:'standard_one',standard_version:2};
  const params=new URLSearchParams({candidate_id:source.id,candidate_hash:source.content_hash});
  assert.deepEqual(readTrialBinding(params),source);
  assert.equal(readTrialBinding(new URLSearchParams()),undefined);
  params.set('standard_id',approved.standard_id);
  assert.equal(readTrialBinding(params),null);
  params.set('standard_version','2');
  assert.deepEqual(readTrialBinding(params),approved);
  params.delete('candidate_hash');
  assert.equal(readTrialBinding(params),null);
  const form=trialRequest(request.metric_id,'single_day',dates,approved);
  const match={...plan,request:form};
  assert.deepEqual(bindTrialPreview(form,match,match.content_hash,true).submission.candidate_binding,approved);
  for(const wrong of [undefined,source,{...approved,standard_version:1},{...approved,id:'mgi_peer'}]) {
    const other={...match,request:{...form,candidate_binding:wrong}};
    assert.throws(()=>bindTrialPreview(form,other,match.content_hash,true));
    assert.throws(()=>verifyTrialReceipt('run',match,{id:'run',plan:other}));
  }
  assert.throws(()=>bindTrialPreview(form,{...match,plan_hash:undefined},match.content_hash,false));
});

test('试算定义可以独立展示，报表、待核验项与缺少详情的节点保留各自身份',()=>{
  const report={id:'mgi_orders',label:'有效订单数',business_status:'approved',directory_only:true,origin:'metabase_card'};
  const pending={id:'ec_orders',label:'订单数',business_status:'pending'};
  const items=[...nodes.map(node=>({id:node.id,label:node.label,business_status:node.kind==='atomic'?'approved':'trial_definition'})),report,pending];
  const family=catalogFamilyNodes(items,{nodes:[...nodes,{...nodes[1],id:report.id},{...nodes[1],id:'missing'}]});
  assert.deepEqual(family.map(node=>node.id),nodes.map(node=>node.id));
  const view=metricCatalogView(items,nodes[3].id,true,'ＧＭＶ',family);
  assert.deepEqual(view.items.map(item=>item.id),nodes.map(node=>node.id));
  assert.equal(view.selectedId,nodes[3].id);
  assert.equal(view.items[3].business_status,'trial_definition');
  assert.equal(view.pendingCount,1);
  assert.equal(metricCatalogView(items,report.id,true,report.id,family).selectedId,report.id);
  assert.deepEqual(catalogFamilyNodes(items),[]);
  assert.deepEqual(metricCatalogView(items,'',true).items.map(item=>item.id),[nodes[0].id,report.id]);
});

test('五个入口保留实际指标、快照和窗口，单日请求覆盖表单中遗留的结束日',()=>{
  for (const node of nodes) assert.deepEqual(trialRequest(node.id,node.window,dates),{
    metric_id:node.id, start:dates.start, end:node.window==='range'?dates.end:dates.start, partition:dates.partition,
  });
  assert.deepEqual(trialRequest(nodes[3].id,'single_day',{start:dates.start,partition:dates.partition}),request);
});

test('一次预览产生可重试的固定提交参数，新操作使用不同幂等键',()=>{
  const bound=bindTrialPreview(request,plan,plan.content_hash,true);
  const first=structuredClone(bound.submission);
  assert.deepEqual(bound.submission,{...request,expected_hash:plan.content_hash,expected_plan_hash:plan.plan_hash,idempotency_key:first.idempotency_key});
  assert.match(first.idempotency_key,/^[a-f0-9]{32}$/);
  assert.deepEqual(first,bound.submission);
  assert.notEqual(bindTrialPreview(request,plan,plan.content_hash,true).submission.idempotency_key,first.idempotency_key);
  assert.equal(bindTrialPreview(request,{...plan,can_trial:false},plan.content_hash,true).submission,null);
});

test('指标、日期、快照、版本或计划摘要不匹配时拒绝启用试算；兼容旧接口的严格字段集',()=>{
  for (const key of ['metric_id','start','end','partition']) {
    assert.throws(()=>bindTrialPreview(request,{...plan,request:{...request,[key]:'other'}},plan.content_hash,true));
  }
  assert.throws(()=>bindTrialPreview(request,{...plan,metric_id:'ec_gmv'},plan.content_hash,true));
  assert.throws(()=>bindTrialPreview(request,plan,'other-content-hash',true));
  const legacy={...plan,plan_hash:undefined};
  assert.throws(()=>bindTrialPreview(request,legacy,plan.content_hash,true));
  assert.deepEqual(bindTrialPreview(request,legacy,plan.content_hash,false).submission,{...request,expected_hash:plan.content_hash});
});

test('回执验证和回读兼容性覆盖串指标、串日期、串版本与串运行编号',()=>{
  const receipt={id:'trial-A',state:'succeeded',plan,result:{rows:[]}};
  assert.equal(verifyTrialReceipt(receipt.id,plan,receipt),receipt);
  assert.throws(()=>verifyTrialReceipt('trial-B',plan,receipt));
  assert.throws(()=>verifyTrialReceipt(receipt.id,plan,{...receipt,plan:null}));
  for (const wrong of [{metric_id:'ec_gmv'},{request:{...request,partition:dates.start}}, {content_hash:'wrong'}, {plan_hash:'wrong'}]) {
    assert.throws(()=>verifyTrialReceipt(receipt.id,plan,{...receipt,plan:{...plan,...wrong}}));
  }
  const old={...plan,plan_hash:undefined};
  assert.ok(verifyTrialReceipt(receipt.id,old,{...receipt,plan:old}));
});

test('小时使用两位显示，耗时区分缺失、零、毫秒和秒',()=>{
  assert.deepEqual([0,'00','7','23',null].map(displayHour),['00','00','07','23','NULL']);
  assert.equal(trialElapsed({started:12,finished:12}),'0 毫秒');
  assert.equal(trialElapsed({started:12,finished:12.125}),'125 毫秒');
  assert.equal(trialElapsed({started:12,finished:13.5}),'1.5 秒');
  assert.equal(trialElapsed({started:12,finished:null}),'—');
});
