import test from 'node:test';
import assert from 'node:assert/strict';
import {publishedRelationGraph, publishedRelationRows} from '../src/publishedRelationRows.ts';

const tob = {kind:'entity', semantic_id:'biz:ec_tob_order_sku_snapshot', name:'订单商品明细', revision_id:'tob'};
const peer = {kind:'entity', semantic_id:'biz:order', name:'商城订单', revision_id:'order'};
const other = {...peer, semantic_id:'biz:other', name:'另一个对象'};
const live = (id, source, target) => ({kind:'relation', semantic_id:'biz:'+id, name:'同名关系', revision_id:'rev-'+id,
  relation_endpoints:{source, target}});
const candidates = [
  {relation:'订单商品明细属于商城订单', source_keys:['tenant_id','order_no'], target_keys:['tenant_id','order_no'],
    cardinality:'many_to_one', state:'候选，需与规范订单实体及关联覆盖核验'},
  {relation:'订单商品明细关联商品/SKU', source_keys:['tenant_id','product_id','sku_id','source_supply_id','external_sku_id_snapshot'],
    cardinality:'可能多种身份映射，不合并为一个键', state:'候选，商品/商城SKU/供应商SKU身份须拆开确认'},
  {relation:'订单商品明细映射到履约单及供应节点', source_keys:['tenant_id','order_no','order_sku_id','external_sku_id_snapshot'],
    cardinality:'one_to_many', state:'DDL提示当前供应节点可能一对多，关联完整性待核验'},
  {relation:'订单商品明细呈现支付与退款分摊', source_keys:['tenant_id','order_no','order_sku_id'],
    cardinality:'many_to_many_or_allocation', state:'宽表金额分摊不是支付或退款流水身份；不得代替资金事件实体'},
];
const definition = {relationship_candidates:candidates};
const rowsFor = (items, def=definition) => publishedRelationRows(tob.semantic_id,def,[],items);

test('TOB 四项原声明各占一行与一个候选说明节点，缺键保留，标题中的对象名不会绑定到可见实体', () => {
  const rows=rowsFor([tob,peer]);
  assert.deepEqual(rows.map(row=>row.title),candidates.map(row=>row.relation));
  rows.forEach((row,i)=>{
    assert.equal(row.kind,'candidate');
    assert.ok(row.statement);
    assert.deepEqual(JSON.parse(row.candidate.original),candidates[i]);
    assert.deepEqual(row.candidate.declaredKeys,{source:candidates[i].source_keys,target:candidates[i].target_keys||[]});
    assert.equal(row.candidate.cardinality,candidates[i].cardinality);
    assert.equal(row.candidate.constraint,candidates[i].state);
  });
  const graph=publishedRelationGraph(rows);
  assert.equal(graph.nodes.length,5);
  assert.equal(graph.edges.length,4);
  assert.equal(graph.nodes.filter(n=>n.kind==='候选说明').length,4);
  assert.ok(graph.nodes.every(n=>n.id!=='asset:'+peer.semantic_id));
  assert.ok(graph.edges.every(e=>e.status==='candidate' && e.label==='修订内候选'));
});

test('两个同名的正式关系按稳定端点匹配方向，各自保留可跳转修订 ID', () => {
  const a=live('in',peer.semantic_id,tob.semantic_id), b=live('out',tob.semantic_id,peer.semantic_id);
  const rows=rowsFor([tob,peer,a,b,other,live('unrelated',other.semantic_id,peer.semantic_id)]);
  const formal=rows.filter(row=>row.kind==='live');
  assert.deepEqual(formal.map(r=>[r.from.label,r.to.label,r.revisionId]),[
    [peer.name,tob.name,'rev-in'],[tob.name,peer.name,'rev-out']]);
  assert.equal(formal[0].title,formal[1].title);
  assert.deepEqual(publishedRelationGraph(formal).edges.map(r=>[r.source,r.target,r.status]),[
    ['asset:'+peer.semantic_id,'asset:'+tob.semantic_id,'live'],['asset:'+tob.semantic_id,'asset:'+peer.semantic_id,'live']]);
});

test('撤销关系或对端权限后只按当前清单取边，旧格式缺少端点信息时安全跳过',()=>{
  const r=live('out',tob.semantic_id,peer.semantic_id);
  for(const items of [[tob,peer],[tob,r],[tob,peer,{...r,relation_endpoints:undefined}],
    [tob,peer,{...r,kind:'property'}]]) assert.deepEqual(rowsFor(items,{}),[]);
  assert.deepEqual(rowsFor([r,peer]),[]);
});

test('同名候选说明不合并，历史字符串保留原文与角色，候选角色始终独立于正式端点',()=>{
  const symbolic = {relation:'同名关系',source:tob.name,target:peer.name};
  const def = {relationship_candidates:[candidates[0],candidates[0],symbolic,'订单与商城订单：按 order_no 关联。','需确认对象']};
  const rows=rowsFor([tob,peer,live('out',tob.semantic_id,peer.semantic_id)],def);
  assert.notEqual(rows[0].to.id,rows[1].to.id);
  assert.equal(rows[2].to.id,'role:商城订单');
  assert.equal(rows[3].to.id,'role:商城订单');
  assert.deepEqual(rows[3].candidate.keys,['order_no']);
  assert.equal(rows[4].candidate.original,'需确认对象');
  assert.equal(rows[5].to.id,'asset:'+peer.semantic_id);
});
