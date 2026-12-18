import assert from 'node:assert/strict';
import test from 'node:test';
import {canReview, checkTrial, decisionBody, emptyFilters, governanceHash, initialDraft, listPath,
  metricExamplesHash, parseWorkbenchHash, publishedStandardHash, standardVersionHash, workbenchRoot} from '../src/MetricWorkbenchModel.ts';

const first = {id: 'paid/orders', name: '客单价', topic_id: 'ticket', topic_name: '客单价',
  content_hash: 'a'.repeat(64), review_version: 0, unit: '元/单', grain: '订单',
  definition: '按订单去重', formula: 'amount / orders'};
const second = {...first, id: 'paid/buyers', content_hash: 'b'.repeat(64), review_version: 4, unit: '元/人'};
const standard = {id: 'standard-ticket', version: 7};
const binding = {id: first.id, content_hash: first.content_hash};
const ready = {metric_id: 'template-a', binding, reason: ''};
const base = {reason: '逐项复核选中来源', expected_hash: first.content_hash, expected_version: 0};
const draft = (item, action, extra = {}) => ({...initialDraft(item), action, reason: ' 逐项复核选中来源 ', ...extra});

test('主题、候选深链保留特殊字符并独立于已治理页签', () => {
  const hash = governanceHash('交易 & 退款', first.id);
  assert.deepEqual(parseWorkbenchHash(hash), {topic: '交易 & 退款', candidate: first.id, standards: false, published: null});
  assert.equal(governanceHash(), '#metric-governance');
  assert.equal(parseWorkbenchHash('#workbench').standards, false);
  assert.equal(parseWorkbenchHash('#governed-metrics?candidate=x').candidate, '');
  assert.equal(parseWorkbenchHash('#governed-metrics').standards, true);
  assert.equal(parseWorkbenchHash('#metric-examples?view=published&standard_id=x').published, null);
  assert.deepEqual(parseWorkbenchHash(publishedStandardHash()).published, {id: ''});
  assert.deepEqual(parseWorkbenchHash(publishedStandardHash('GMV & 退款')).published, {id: 'GMV & 退款'});
});

test('已收藏的标准、治理版本和示例的返回目标分别保留业务 ID', () => {
  const id = 'std / GMV & 退款';
  const live = publishedStandardHash(id);
  assert.equal(live, '#governed-metrics?' + new URLSearchParams({view: 'published', standard_id: id}));
  for (const versions of [standardVersionHash(id), '#governed-metrics?' + new URLSearchParams({standard_id: id})]) {
    const route = parseWorkbenchHash(versions);
    assert.equal(route.standardId, id);
    assert.equal(route.standards, true);
    assert.equal(route.published, null);
  }
  const [section, query] = metricExamplesHash('ec_gmv_hourly', id).split('?');
  assert.equal(section, '#metric-examples');
  assert.deepEqual(Object.fromEntries(new URLSearchParams(query)), {metric_id: 'ec_gmv_hourly', from_standard: id});
});

test('两级目录发送同一组搜索、来源和状态，页码与服务契约一致', () => {
  const filters = {q: ' 别名 & 报表 ', status: 'hold', source_id: '来源 / 甲'};
  for (const [topic, path] of [['', '/topics'], ['a/b', '/topics/a%2Fb/candidates']]) {
    const url = new URL(listPath(topic, filters, 3), 'http://fixture.invalid');
    assert.equal(url.pathname, workbenchRoot + path);
    assert.deepEqual(Object.fromEntries(url.searchParams), {q: '别名 & 报表', status: 'hold',
      source_id: filters.source_id, page: '3', page_size: '25'});
  }
  assert.equal(new URL(listPath('', emptyFilters, 1), 'http://fixture.invalid').searchParams.get('source_id'), '');
});

test('候选试算只接收本来源 ID 与内容摘要，并返回原绑定对象', () => {
  const checked = checkTrial(ready, first);
  assert.equal(checked.ready, true);
  assert.equal(checked.metricId, ready.metric_id);
  assert.strictEqual(checked.binding, binding);
  for (const trial of [
    {...ready, binding: {...binding, id: second.id}}, {...ready, binding: {...binding, content_hash: second.content_hash}},
    {...ready, metric_id: null}, {...ready, binding: null}, undefined,
  ]) assert.equal(checkTrial(trial, first).ready, false);
  assert.equal(checkTrial({...ready, binding: null, reason: '缺退款窗口证据'}, first).reason, '缺退款窗口证据');
});

test('标准页必须同时绑定标准 ID 和当前版本；四种部分或过期绑定均禁用', () => {
  const exact = {...binding, standard_id: standard.id, standard_version: standard.version};
  const checked = checkTrial({...ready, binding: exact}, standard);
  assert.equal(checked.ready, true);
  assert.strictEqual(checked.binding, exact);
  for (const invalid of [binding, {...binding, standard_id: standard.id}, {...binding, standard_version: standard.version},
    {...exact, standard_version: standard.version - 1}, {...exact, standard_id: 'another-standard'}]) {
    // A response may include other source fields. The page is still a standard.
    assert.equal(checkTrial({...ready, binding: invalid}, {...standard, content_hash: first.content_hash}).ready, false);
  }
});

test('同主题采纳两份定义时各自绑定来源版本；仅显式修订才传目标', () => {
  for (const [item, usage] of [[first, '订单均价'], [second, '买家均价']]) {
    const body = decisionBody(item, draft(item, 'adopt', {usage}));
    assert.equal(body.expected_hash, item.content_hash);
    assert.equal(body.expected_version, item.review_version);
    assert.equal(body.usage, usage);
    assert.equal(body.unit, item.unit);
    assert.equal(body.definition, item.definition);
    assert.equal(body.kind, 'unclassified');
    assert.deepEqual(body.dependencies, []);
    assert.equal('target_id' in body, false);
  }
  const edit = decisionBody(first, draft(first, 'adopt', {usage: '订单均价', target: standard}));
  assert.equal(edit.target_id, standard.id);
  assert.equal(edit.target_version, standard.version);
});

test('派生与复合指标绑定每个上游修订，切回原子时清除不可见依赖', () => {
  const refs = [{id: 'gmv', version: 9}, {id: 'orders', version: 2}];
  for (const kind of ['derived', 'composite']) {
    const derived = draft(first, 'adopt', {kind, usage: '经营分析', dependencies: refs, formula: ' gmv / orders '});
    assert.deepEqual(decisionBody(first, derived).dependencies, refs);
    assert.equal(decisionBody(first, derived).formula, 'gmv / orders');
    assert.throws(() => decisionBody(first, {...derived, formula: ''}));
    assert.throws(() => decisionBody(first, {...derived, dependencies: []}));
    assert.deepEqual(decisionBody(first, {...derived, kind: 'atomic'}).dependencies, []);
  }
});

test('关联和视图固定目标版本，视图必须提交维度', () => {
  const fields = {target: standard, dimension: ' 下单小时 ', usage: '小时趋势'};
  const link = {...base, action: 'link', target_id: standard.id, target_version: standard.version, usage: '小时趋势'};
  assert.deepEqual(decisionBody(first, draft(first, 'link', fields)), link);
  assert.deepEqual(decisionBody(first, draft(first, 'view', fields)), {...link, action: 'view', dimension: '下单小时'});
  assert.throws(() => decisionBody(first, draft(first, 'view', {...fields, dimension: ''})));
  assert.throws(() => decisionBody(first, draft(first, 'link')));
});

test('移入已有或新建主题分别传唯一目标，其他判定仅提交审核事实', () => {
  assert.deepEqual(decisionBody(first, draft(first, 'move', {topic_id: 'unassigned'})), {...base, action: 'move', topic_id: 'unassigned'});
  assert.deepEqual(decisionBody(first, draft(first, 'move', {topic_name: '  平均支付 '})), {...base, action: 'move', topic_name: '平均支付'});
  assert.throws(() => decisionBody(first, draft(first, 'move', {topic_id: first.topic_id})));
  for (const action of ['hold', 'exclude', 'conflict']) {
    assert.deepEqual(decisionBody(first, draft(first, action, {target: standard})), {...base, action});
  }
  assert.throws(() => decisionBody(first, draft(first, 'hold', {reason: '  '})));
  assert.throws(() => decisionBody({...first, content_hash: ''}, draft(first, 'hold')));
});

test('审核界面限管理员和审核人，普通读者与维护 Agent 进入只读目录', () => {
  assert.equal(canReview('admin'), true);
  assert.equal(canReview('reviewer'), true);
  for (const role of ['reader', 'agent', '', 'other']) assert.equal(canReview(role), false);
});
