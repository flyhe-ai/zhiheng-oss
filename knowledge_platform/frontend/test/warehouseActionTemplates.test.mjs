import assert from 'node:assert/strict';
import test from 'node:test';
import { warehouseActionTemplates } from '../src/warehouseActionTemplates.ts';
import { buildDefinition } from '../src/governedOntologyForm.ts';

const revision = {
  id: 'ont_demopay_approved',
  semantic_id: 'biz:demopay_order',
  name: '示例支付订单商品事件快照',
  kind: 'entity',
  state: 'approved',
  definition: {
    physical_table: 'dwd_ec.dwd_trade_df_demopay_order_detail',
    identity: ['parent_order_no', 'sku_id'],
    actions: [],
  },
  evidence: [{ evidence_id: 'entity_only' }],
};

test('示例支付 DWD 可分别设计 DWS、ADS 和报表，均保持本实体与方案级权限', () => {
  const templates = warehouseActionTemplates(revision);
  assert.deepEqual(templates.map(item => item.type).sort(), ['ADS', 'DWS', 'report']);
  assert.equal(new Set(templates.map(item => item.values.name)).size, 3);
  for (const { values } of templates) {
    assert.equal(values.kind, 'action');
    assert.equal(values.subject, revision.semantic_id);
    assert.equal(buildDefinition('action', values).execution_level, 'plan_only');
    assert.deepEqual(values.evidence_ids, []);
    assert.ok(!values.candidate_origin);
  }
});

test('旧修订的 source_table 绑定仍可设计，字段名或名称本身不代表 DWD 实体', () => {
  const older = { ...revision, definition: { source_table: revision.definition.physical_table } };
  assert.equal(warehouseActionTemplates(older).length, 3);
  for (const definition of [
    {},
    { physical_table: 'ads_ec.ads_demopay_order' },
    { physical_table: 'dwd_finance.dwd_orders' },
    { physical_table: 'dwd_ec.dwd_orders extra' },
  ]) {
    assert.deepEqual(warehouseActionTemplates({ ...revision, definition }), []);
  }
  assert.deepEqual(warehouseActionTemplates({ ...revision, kind: 'relation' }), []);
});

test('已登记动作和审批状态与预填表单相互独立，编辑方案不会改动已有修订', () => {
  const selected = structuredClone(revision);
  selected.definition.actions = [{ name: '已有动作', state: 'approved' }];
  const saved = structuredClone(selected);
  const [first] = warehouseActionTemplates(selected);
  first.values.name = '本次编辑';
  first.values.evidence_ids.push('manual_evidence');
  assert.deepEqual(selected, saved);
  const [next] = warehouseActionTemplates(selected);
  assert.notEqual(next.values.name, first.values.name);
  assert.deepEqual(next.values.evidence_ids, []);
});
