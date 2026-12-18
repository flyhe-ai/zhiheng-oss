import test from 'node:test';
import assert from 'node:assert/strict';
import {analysisCatalogItems, ontologyCatalogItems} from '../src/ontologyCatalogView.mjs';
import {analysisDimensionRows} from '../src/analysisCatalogView.mjs';

test('对象与建模目录不再混列指标和分析维度', () => {
  const source = [
    {id:'ec_order',asset_type:'entity'},
    {id:'valid_order',asset_type:'concept'},
    {id:'role:demo_channel_root',asset_type:'business'},
    {id:'order.pay_time',asset_type:'dimension'},
    {id:'ec_gmv',asset_type:'metric'},
  ];
  assert.deepEqual(ontologyCatalogItems(source).map(item=>item.id), ['ec_order','valid_order','role:demo_channel_root']);
  assert.deepEqual(analysisCatalogItems(source).map(item=>item.id), ['order.pay_time','ec_gmv']);
});

test('分析维度映射保留业务对象名称和物理证据字段', () => {
  const rows = analysisDimensionRows([
    {id:'order.pay_time',label:'支付时间',asset_type:'dimension',entity:'ec_order',physical:{table:'dwd_ec.order_detail',field:'pay_time'},evidence:[{path:'dimensions.yaml'}]},
    {id:'order.unknown',label:'未映射维度',asset_type:'dimension',entity:'missing',definition:{},evidence:[]},
  ], [{id:'ec_order',label:'电商订单'}]);
  assert.equal(rows[0].entity_label,'电商订单');
  assert.equal(rows[0].mapping_table,'dwd_ec.order_detail');
  assert.equal(rows[0].mapping_field,'pay_time');
  assert.equal(rows[1].entity_label,'missing');
});
