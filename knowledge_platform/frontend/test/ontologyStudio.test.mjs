import test from 'node:test';
import assert from 'node:assert/strict';
import {referenceSeed} from '../src/ontologyStudio.ts';

test('参考对象预填说明但不猜测正式ID、身份或证据',()=>{
 const seed=referenceSeed({id:'ec_order',label:'电商订单',asset_type:'entity',business_definition:'用户形成的交易',definition:{primary_key:'order_no'},physical:{table:'dws_ec.orders'}},'entity');
 assert.equal(seed.values.kind,'entity');assert.equal(seed.values.name,'电商订单');assert.equal(seed.values.description,'用户形成的交易');
 assert.equal(seed.values.semantic_id,undefined);assert.equal(seed.values.identity,undefined);assert.equal(seed.values.evidence_ids,undefined);
 assert.match(seed.note,/参考/);assert.deepEqual(seed.blocks,[]);
});

test('添加属性只预填已有字段，未知类型及所属对象须显式确认',()=>{
 const seed=referenceSeed({id:'ec_order',label:'电商订单'},'property',{label:'订单金额',field:'order_amt',data_type:null,nullable:null});
 assert.equal(seed.values.name,'订单金额');assert.equal(seed.values.field,'order_amt');
 assert.equal(seed.values.subject,undefined);assert.equal(seed.values.nullable,undefined);assert.equal(seed.values.data_type,undefined);
});

test('关系和约束预填不猜测端点、关联键与审核状态',()=>{
 for(const kind of ['relation','rule']){
  const seed=referenceSeed({id:'ec_order',label:'电商订单'},kind);
  assert.equal(seed.values.source,undefined);assert.equal(seed.values.target,undefined);assert.equal(seed.values.keys,undefined);assert.equal(seed.values.state,undefined);
 }
});

test('字段绑定作为可选属性映射保存，旧属性无表名时保持兼容',async()=>{
 const {buildDefinition,formValuesFromDefinition}=await import('../src/governedOntologyForm.ts');
 const def={description:'商品行金额',subject:'biz:order',field:'order_amt',data_type:'decimal(18,2)',nullable:true,table:'dwd_ec.order_sku'};
 assert.deepEqual(buildDefinition('property',formValuesFromDefinition('property',def)),def);
 const {table,...old}=def;assert.deepEqual(buildDefinition('property',old),old);
});
