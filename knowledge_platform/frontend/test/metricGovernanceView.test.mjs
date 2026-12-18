import test from 'node:test';
import assert from 'node:assert/strict';
import {firstBatchGroup, governanceTrialMetric, lineageIssue, matchesGovernanceScope, priorCatalogStatus,
  publicationRequest, publicationView, summarizeGovernance} from '../src/metricGovernanceView.ts';

test('首批业务指标按业务名归组，来源定义仍各自保留', () => {
  assert.equal(firstBatchGroup({metric_id: 'ec_gmv', name: 'GMV'}), 'gmv');
  assert.equal(firstBatchGroup({metric_id: null, name: '已完成退款金额'}), 'refund');
  assert.equal(firstBatchGroup({metric_id: null, name: '有效交易订单数'}), 'valid_orders');
  assert.equal(firstBatchGroup({metric_id: null, name: '广告GMV消耗'}), undefined);
});

test('治理列表把血缘缺口写成人能处理的提示', () => {
  assert.equal(lineageIssue({lineage: {status: 'metadata_access_denied'}}), 'Metabase 无权读取上游，底表待核实');
  assert.equal(lineageIssue({lineage: {requires_dwd_dws_modeling: true}}), '直接读取 ODS，需评估 DWD/DWS 加工');
  assert.equal(lineageIssue({lineage: {excluded_source: true}}), '引用了已排除的订单表');
});

test('首页汇总首批主题、待审核和关系/来源待核实项', () => {
  const summary = summarizeGovernance([
    {metric_id: 'ec_gmv', name: '电商GMV', state: 'pending_review', lineage: {tables: ['dws_ec.orders']}},
    {metric_id: null, name: '有效交易订单数', state: 'conflict', lineage: {tables: ['dwd_ec.orders']}},
    {metric_id: null, name: '退款金额', state: 'pending_review', lineage: {status: 'no_physical_tables'}},
    {metric_id: 'other', name: '用户数', state: 'confirmed', lineage: {tables: ['dws_ec.users']}},
  ]);

  assert.deepEqual(summary.firstBatch, {gmv: 1, valid_orders: 1, refund: 1});
  assert.equal(summary.pending, 2);
  assert.equal(summary.conflicts, 1);
  assert.equal(summary.lineageGaps, 1);
});

test('需建模队列包含首批以外的已标记指标，并排除其他治理状态', () => {
  const rows = [
    {name: '复购率', state: 'requires_modeling'},
    {name: '退款金额', state: 'requires_modeling'},
    {name: '留存率', state: 'pending_review', lineage: {requires_dwd_dws_modeling: true}},
    {name: 'GMV', state: 'new_candidate'},
    {name: '客单价', state: 'conflict'},
  ];

  assert.deepEqual(
    rows.filter(row => matchesGovernanceScope(row, 'requires_modeling')).map(row => row.name),
    ['复购率', '退款金额'],
  );
});

test('各概览数字与实际筛选一致，冲突和血缘问题仅在确实重叠时同时计入',()=>{
  const rows=[{state:'conflict'}, {state:'pending_review',lineage:{status:'no_physical_tables'}},{state:'conflict',lineage:{excluded_source:true}},{state:'requires_modeling'}];
  const counts=summarizeGovernance(rows);
  for(const [scope,expected] of [['conflict',[0,2]],['lineage',[1,2]],['pending',[1]],['attention',[0,1,2,3]]])assert.deepEqual(rows.map((r,i)=>matchesGovernanceScope(r,scope)?i:null).filter(i=>i!==null),expected);
  assert.equal(counts.conflicts,2); assert.equal(counts.lineageGaps,2);
});

const candidate = {state: 'new_candidate', content_hash: 'a'.repeat(64), review_reason: '审核确认独立口径',
  publication: {status: 'never', version: 0, history: []}};
const first = {action: 'publish', version: 8, at: 1796000000, actor: 'reviewer', reason: '业务验收'};
const removed = {action: 'withdraw', version: 31, at: first.at, actor: 'admin', reason: '修订口径'};
const published = {...candidate, state: 'catalog_published',
  publication: {status: 'published', version: first.version, history: [first]}};
const withdrawn = {...candidate, state: 'catalog_withdrawn',
  publication: {status: 'withdrawn', version: removed.version, history: [removed, first]}};

test('首次上架可沿用审核理由，每个目录动作绑定当前来源和真实目录游标', () => {
  for (const [row, action, reason, expectedVersion] of [
    [candidate, 'publish', candidate.review_reason, 0],
    [published, 'withdraw', '撤回旧口径', 8],
    [withdrawn, 'publish', '复核后恢复', 31],
  ]) {
    const view = publicationView(row);
    assert.deepEqual(view.controls.map(c => c.action), [action]);
    assert.equal(view.controls[0].initialReason, row === candidate ? candidate.review_reason : '');
    assert.deepEqual(publicationRequest(row, action, '  ' + reason + '  '),
      {expected_hash: row.content_hash, expected_version: expectedVersion, reason});
    assert.equal(publicationRequest(row, action, ' \n '), null);
    assert.equal(publicationRequest(row, action === 'publish' ? 'withdraw' : 'publish', reason), null);
  }
  assert.deepEqual(publicationView(withdrawn).history, [removed, first]);
});

test('新版待审仍可撤下线上旧版；撤下后必须先审核新版才能再次上架', () => {
  const newHash = 'b'.repeat(64);
  const pending = {...published, state: 'pending_review', content_hash: newHash};
  assert.equal(priorCatalogStatus(pending), '旧版已上架');
  assert.deepEqual(publicationView(pending).controls.map(c => c.action), ['withdraw']);
  assert.deepEqual(publicationRequest(pending, 'withdraw', '旧版过期'),
    {expected_hash: newHash, expected_version: 8, reason: '旧版过期'});
  for (const state of ['pending_review', 'conflict', 'confirmed', 'requires_modeling', 'rejected']) {
    assert.deepEqual(publicationView({...withdrawn, state}).controls, []);
  }
  const reviewed = {...withdrawn, state: 'new_candidate', content_hash: newHash};
  assert.equal(priorCatalogStatus(reviewed), '目录已下架');
  assert.equal(publicationView(reviewed).controls[0].button, '重新上架到指标目录');
  assert.equal(publicationRequest(reviewed, 'publish', '审核新版').expected_hash, newHash);
});

test('旧版在线、新版已审时可以直接替换或撤下，两种操作独立取理由', () => {
  const reviewed = {...published, state: 'new_candidate', content_hash: 'b'.repeat(64)};
  assert.deepEqual(publicationView(reviewed).controls.map(c => [c.action, c.reasonLabel]),
    [['publish', '新版本上架理由'], ['withdraw', '下架理由']]);
  for (const [action, reason] of [['publish', '切换到新版'], ['withdraw', '暂时撤下']]) {
    assert.deepEqual(publicationRequest(reviewed, action, reason),
      {expected_hash: reviewed.content_hash, expected_version: 8, reason});
  }
});

test('详情没有有效目录状态或游标时不能从治理状态推断可执行动作', () => {
  for (const publication of [undefined, null, {status:'published', version:8}, {...candidate.publication, version:7},
    {...withdrawn.publication, version:0}, {...published.publication, version:'8'}, {...published.publication, status:'other'}]) {
    const row = {...candidate, publication};
    assert.equal(publicationView(row), null);
    assert.equal(publicationRequest(row, 'publish', '上架'), null);
  }
  assert.equal(publicationRequest({...candidate, content_hash:''}, 'publish', '上架'), null);
});

test('采集范围外的历史项仍可下架，审核过的候选和同版已下架项均不能上架', () => {
  for (const row of [candidate, published, {...published, state:'new_candidate'}, withdrawn]) {
    const historical = {...row, intake_active:false};
    const view = publicationView(historical);
    assert.deepEqual(view.history, row.publication.history);
    assert.deepEqual(view.controls.map(c => c.action), row.publication.status === 'published' ? ['withdraw'] : []);
    assert.equal(publicationRequest(historical, 'publish', '旧记录'), null);
    assert.deepEqual(publicationView({...row, intake_active:true}).controls, publicationView(row).controls);
  }
});

test('试算只关联完整受控来源身份，与目录上架状态独立', () => {
  const official = {id:'mgi_1', stable_key:'code:ec_gmv', metric_id:'ec_gmv', name:'电商GMV',
    origin:'code_metric', lineage:{execution_scope:'existing_trial'}};
  for (const row of [candidate, published, withdrawn, {...published, state:'pending_review'}]) {
    assert.equal(governanceTrialMetric({...row, ...official}), 'ec_gmv');
  }
  for (const patch of [{stable_key:'code:warehouse:ec_gmv'}, {stable_key:'metabase:7:ec_gmv'}, {stable_key:undefined},
    {metric_id:'another'}, {origin:'metabase_card'}, {lineage:{execution_scope:'governance_only'}},
    {lineage:{...official.lineage, excluded_source:true}}, {lineage:undefined}]) {
    assert.equal(governanceTrialMetric({...official, ...patch}), undefined);
  }
});
