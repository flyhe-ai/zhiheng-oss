import test from 'node:test';
import assert from 'node:assert/strict';
import {metricCatalogView} from '../src/metricCatalogView.ts';

test('指标目录只展示已确认口径，待确认及缺证据不能因已选中进入目录',()=>{
  const items=[{id:'gmv',business_status:'approved'},{id:'orders',business_status:'pending'},{id:'refund',business_status:'pending_time',scope_status:'approved'},{id:'conflict',business_status:'conflict'},{id:'unknown'}];
  const view=metricCatalogView(items,'refund',true);
  assert.deepEqual(view.items.map(x=>x.id),['gmv']);
  assert.equal(view.selectedId,'gmv');
  assert.equal(view.pendingCount,4);
  assert.equal(items[2].business_status,'pending_time');
});

test('目录为空显示空状态；查询工具保留待核查项但不升级状态',()=>{
  const items=[{id:'refund',business_status:'pending_time'},{id:'orders',business_status:'pending'}];
  assert.deepEqual(metricCatalogView(items,'refund',true),{items:[],selectedId:'',pendingCount:2});
  const query=metricCatalogView(items,'refund',false);
  assert.equal(query.selectedId,'refund');
  assert.equal(query.items[0].business_status,'pending_time');
});

test('切换已确认指标时依赖保持对应选择，刷新失去确认后回退',()=>{
  const items=[{id:'gmv',business_status:'approved'},{id:'net',business_status:'approved'}];
  assert.equal(metricCatalogView(items,'net',true).selectedId,'net');
  assert.equal(metricCatalogView([{...items[0]},{...items[1],business_status:'conflict'}],'net',true).selectedId,'gmv');
});

test('指标查询按名称或编码筛选，忽略大小写、首尾空格与全角字符',()=>{
  const items=[{id:'ec_gmv',label:'电商GMV',business_status:'approved'},{id:'ec_net',label:'净成交金额',business_status:'approved'},{id:'ec_refund',label:'退款金额',business_status:'pending_time'}];
  assert.deepEqual(metricCatalogView(items,'ec_net',true,'  ｇｍｖ  ').items.map(x=>x.id),['ec_gmv']);
  assert.equal(metricCatalogView(items,'ec_net',true,'EC_NET').selectedId,'ec_net');
  assert.equal(metricCatalogView(items,'ec_net',true,'净成交').selectedId,'ec_net');
  assert.equal(metricCatalogView(items,'ec_net',true,'退款').items.length,0);
});

test('无匹配时不保留旧指标详情，清空筛选恢复目录和原选择',()=>{
  const items=[{id:'gmv',label:'电商GMV',business_status:'approved'},{id:'net',label:'净成交金额',business_status:'approved'}];
  assert.deepEqual(metricCatalogView(items,'net',true,'不存在'),{items:[],selectedId:'',pendingCount:0});
  assert.equal(metricCatalogView(items,'net',true,'').selectedId,'net');
  assert.equal(metricCatalogView(items,'net',true,'  ').items.length,2);
  assert.equal(items.length,2);
});
