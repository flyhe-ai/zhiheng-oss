import assert from 'node:assert/strict';
import test from 'node:test';
import {readDemopayRelations, demopayRelationGraph} from '../src/demopayRelationRows.ts';

test('payment and refund keep only the declared join keys, not event identity or rejected keys', () => {
  const payment = '订单与支付成功事件：按 client_id + platform_id + shop_id + parent_order_no 关联；payment_event_id 标识逐笔支付，基数需核验。';
  const refund = '订单与退款成功事件：远端规则按 platform_id + parent_order_no 关联，不按子单或退款数组分摊。';
  const rows = readDemopayRelations({relationship_candidates: [payment, refund]});
  assert.deepEqual(rows.map(row => row.keys), [
    ['client_id', 'platform_id', 'shop_id', 'parent_order_no'], ['platform_id', 'parent_order_no'],
  ]);
  assert.deepEqual(rows.map(row => row.original), [payment, refund]);
  assert.equal(rows[0].cardinality, '未确认');
  const graph = demopayRelationGraph(rows);
  assert.equal(graph.nodes.length, 3);
  assert.deepEqual(graph.edges.map(edge => edge.source), ['role:订单', 'role:订单']);
  assert.deepEqual(graph.edges.map(edge => edge.label), ['候选关联', '候选关联']);
});

test('distinguishes child identity and unverified snapshots from join keys', () => {
  const rows = readDemopayRelations({relationship_candidates: [
    '父订单包含多个SKU商品行：由 parent_order_no 连接，SKU行身份为 parent_order_no + sku_id。',
    '订单与供应链子单：保留 supply_chain_sub_order_no 与子单快照，关联键待核验。',
    '订单/商品与售后申请：商品售后与整单取消使用不同 apply_type 和关联键。',
    '示例支付订单与商城主订单：不能按 order_no 关联。',
  ]});
  assert.deepEqual(rows.map(row => row.keys), [['parent_order_no'], [], [], []]);
  assert.equal(rows[0].target, 'SKU商品行');
  assert.equal(rows[0].cardinality, '可包含多个（候选声明）');
  assert.equal(rows[2].source, '订单/商品');
});

test('unresolved statements stay visible in the table without guessed graph endpoints', () => {
  const rows = readDemopayRelations({relationship_candidates: ['需补充双方业务对象和证据', {notes: '保留备注'}]});
  assert.equal(rows.length, 2);
  assert.equal(rows[0].original, '需补充双方业务对象和证据');
  assert.deepEqual(demopayRelationGraph(rows), {nodes: [], edges: []});
  assert.deepEqual(readDemopayRelations({}), []);
});

test('comment evidence requires matching source, event role and complete key list', () => {
  const row = '订单与支付成功事件：按 client_id + platform_id + shop_id + parent_order_no 关联；基数需核验。';
  const note = {source_name: '示例支付 DDL', locator: '行 25–48', evidence_id: 'note1',
    quote: '5. 支付按调用方、平台、店铺、父单关联逐笔明细；退款仍按平台和父单关联，不按子单号或退款数组分摊。'};
  const unrelated = {...note, quote: '支付按平台和父单关联；退款按调用方、平台、店铺、父单关联。'};
  const [payment] = readDemopayRelations({relationship_candidates: [row]}, [
    note, unrelated, {...note, source_name: '非 SQL 业务草稿'},
  ]);
  assert.deepEqual(payment.notes.map(({quote, locator}) => [quote, locator]), [[note.quote, note.locator]]);
  assert.equal(payment.cardinality, '未确认');
});

test('structured values remain raw without parsing keys or endpoints from serialized JSON', () => {
  const [entry] = readDemopayRelations({relationship_candidates: [{'订单与支付成功事件': '按 fake_id 关联。'}]});
  assert.deepEqual([entry.source, entry.target, entry.keys], ['', '', []]);
  assert.ok(entry.original.includes('fake_id'));
});
