import test from 'node:test';
import assert from 'node:assert/strict';
import {compareRepositoryProposal} from '../src/repositoryOntologyDiff.ts';

const observation={id:'e1',kind:'projection',table:'dwd_ec.orders',column:'order_amt',path:'DWD_EC/order.sql',start_line:2,end_line:3};
const buyerObservation={...observation,id:'e2',column:'buyer_id'};
const revision={semantic_id:'biz:order',state:'approved',definition:{physical_table:'dwd_ec.orders',identity:['tenant_id','order_id'],attribute_groups:[{name:'金额',fields:['order_amt']}]}};

test('按精确名称和字段提示已有内容，但不做语义等价推断',()=>{
 const value=compareRepositoryProposal(revision,{kind:'property',name:'order_amt',fields:['order_amt'],evidence_ids:['e1'],unknowns:[]},[observation]);
 assert.equal(value.comparison,'名称与字段值已在当前修订出现');assert.equal(value.insufficient,false);assert.deepEqual(value.current,{attribute_groups:revision.definition.attribute_groups});
});
test('没有同名字段显示为待核验新增线索，不能自动批准',()=>{
 const value=compareRepositoryProposal(revision,{kind:'relation',name:'订单关联买家',fields:['buyer_id'],evidence_ids:['e2'],unknowns:[]},[observation,buyerObservation]);
 assert.equal(value.comparison,'当前修订未发现同名或同字段值');assert.equal(value.insufficient,false);assert.equal(value.evidence[0].path,'DWD_EC/order.sql');
});
test('未知项、业务规则动作和失效证据都被标作证据不足',()=>{
 for(const proposal of [
  {kind:'relation',name:'关系',fields:[],cardinality:'unknown',evidence_ids:['e1'],unknowns:[]},
  {kind:'relation',name:'关系',fields:[],evidence_ids:['e1'],unknowns:['关联键待核验']},
  {kind:'action',name:'生成 ADS',fields:[],evidence_ids:['e1'],unknowns:[]},
  {kind:'rule',name:'业务规则',fields:[],evidence_ids:['missing'],unknowns:[]},
 ]) assert.equal(compareRepositoryProposal(revision,proposal,[observation]).insufficient,true);
});

test('field diff distinguishes registered fields, proposed fields, and citations that do not identify a field',()=>{
 const value=compareRepositoryProposal(revision,{kind:'property',name:'商品金额属性',fields:['order_amt','unmapped_amt','missing_evidence'],evidence_ids:['e1'],unknowns:[]},[observation]);
 assert.deepEqual(value.candidateFields.map(row=>[row.field,row.status,row.evidenceMissing]),[
  ['order_amt','already_registered',false],['unmapped_amt','not_registered',true],['missing_evidence','not_registered',true]]);
 assert.equal(value.insufficient,true);
});

test('relation terms are only compared against relation definitions and never infer cardinality',()=>{
 const withRelation={...revision,definition:{...revision.definition,relationship_candidates:[{name:'订单关联商品',source_keys:['order_sku_id'],target_keys:['sku_id'],cardinality:'unknown'}]}};
 const value=compareRepositoryProposal(withRelation,{kind:'relation',name:'订单关联商品',fields:['order_sku_id','sku_id'],cardinality:'unknown',evidence_ids:['e1'],unknowns:[]},[observation]);
 assert.equal(value.comparison,'名称与字段值已在当前修订出现');assert.equal(value.insufficient,true);
});

test('identity arrays and grouped attribute arrays are recognized as existing ontology fields',()=>{
 const grouped={...revision,definition:{...revision.definition,identity:['tenant_id','order_sku_id','dt'],attribute_groups:{amounts:['order_amt','pay_amt'],items:['sku_no','sku_name']}}};
 const identity=compareRepositoryProposal(grouped,{kind:'identity',name:'订单商品标识',fields:['order_sku_id'],evidence_ids:['e1'],unknowns:['唯一性待验证']},[observation]);
 const property=compareRepositoryProposal(grouped,{kind:'property',name:'金额属性',fields:['order_amt','sku_no'],evidence_ids:['e1'],unknowns:[]},[observation]);
 assert.equal(identity.candidateFields[0].status,'already_registered');
 assert.deepEqual(property.candidateFields.map(row=>row.status),['already_registered','already_registered']);
});
