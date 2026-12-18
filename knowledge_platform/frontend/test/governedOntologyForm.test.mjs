import assert from 'node:assert/strict';
import test from 'node:test';
import {buildDefinition, definitionGaps, formValuesFromDefinition} from '../src/governedOntologyForm.ts';

test('从领域声明整理关系可还原成对的键，审核对象、时间和证据仍需选择', async () => {
  const {relationFormFromDeclaration} = await import('../src/governedOntologyForm.ts');
  const row = {
    id: 'ec_item_sku', name: '订单商品关联 SKU', source: {label: '订单商品'}, target: {label: 'SKU'},
    condition: {left: 'sku_no + tenant_id', right: 'sku_code + tenant_id', cardinality: 'many_to_one'},
  };
  const values = relationFormFromDeclaration(row);
  assert.equal(values.name, row.name);
  assert.equal(values.cardinality, 'many_to_one');
  assert.deepEqual(values.keys, [{source: 'sku_no', target: 'sku_code'}, {source: 'tenant_id', target: 'tenant_id'}]);
  assert.deepEqual(definitionGaps('relation', buildDefinition('relation', values)), ['业务说明', '起点对象', '终点对象', '时间适用范围']);
  assert.deepEqual(values.evidence_ids, []);
  assert.equal(relationFormFromDeclaration({...row, outside_query_scope: true}), undefined);
  const ambiguous = relationFormFromDeclaration({...row, condition: {left: 'sku_no + tenant_id', right: 'sku_no', cardinality: 'one_to_one_latest'}});
  assert.deepEqual(ambiguous.keys, []);
  assert.equal(ambiguous.cardinality, undefined);
});

test('manual relation form preserves its description, direction, keys, cardinality and time scope', () => {
  const definition = buildDefinition('relation', {
    description: '一张订单包含多个商品行',
    source: 'biz:ec_order',
    target: 'biz:ec_order_line',
    cardinality: 'one_to_many',
    temporal: 'same_snapshot',
    keys: [
      {source: 'tenant_id', target: 'tenant_id'},
      {source: 'new_order_no', target: 'new_order_no'},
    ],
  });

  assert.deepEqual(definition, {
    description: '一张订单包含多个商品行',
    source: 'biz:ec_order',
    target: 'biz:ec_order_line',
    cardinality: 'one_to_many',
    temporal: 'same_snapshot',
    keys: [
      {source: 'tenant_id', target: 'tenant_id'},
      {source: 'new_order_no', target: 'new_order_no'},
    ],
  });
});

test('manual entity and property forms keep human descriptions and typed identity fields', () => {
  assert.deepEqual(buildDefinition('entity', {
    description: '  一次客户发起的交易承诺  ',
    identity: ['tenant_id', 'new_order_no'],
  }), {
    description: '一次客户发起的交易承诺',
    identity: ['tenant_id', 'new_order_no'],
  });

  assert.deepEqual(buildDefinition('property', {
    description: '订单商品实际成交金额，单位元，不含运费',
    subject: 'biz:ec_order_line',
    field: 'order_amt',
    data_type: 'decimal(18,2)',
    nullable: false,
  }), {
    description: '订单商品实际成交金额，单位元，不含运费',
    subject: 'biz:ec_order_line',
    field: 'order_amt',
    data_type: 'decimal(18,2)',
    nullable: false,
  });
});

test('editing an existing relation refills its keys and exposes missing review fields', () => {
  const values = formValuesFromDefinition('relation', {
    description: '订单包含商品行',
    source: 'biz:ec_order',
    target: 'biz:ec_order_line',
    cardinality: 'one_to_many',
    temporal: 'same_snapshot',
    keys: [{source: 'tenant_id', target: 'tenant_id'}],
  });
  assert.deepEqual(values.keys, [{source: 'tenant_id', target: 'tenant_id'}]);
  assert.deepEqual(definitionGaps('relation', values), []);
  assert.deepEqual(definitionGaps('relation', {keys: [{source: 'order_no', target: 'order_no'}]}), [
    '业务说明', '起点对象', '终点对象', '关系基数', '时间适用范围',
  ]);
});

test('manual ontology forms keep human descriptions for identity and lifecycle definitions', () => {
  assert.deepEqual(buildDefinition('identity', {
    description: '在租户范围内唯一标识一个订单',
    subject: 'biz:ec_order',
    keys: ['tenant_id', 'new_order_no'],
    scope: 'tenant',
  }), {
    description: '在租户范围内唯一标识一个订单',
    subject: 'biz:ec_order',
    keys: ['tenant_id', 'new_order_no'],
    scope: 'tenant',
  });

  assert.deepEqual(buildDefinition('lifecycle', {
    description: '描述订单从下单到完成的业务状态变化',
    subject: 'biz:ec_order',
    states: ['待支付', '已支付'],
    transitions: [{from: '待支付', to: '已支付', event: '支付成功'}],
  }), {
    description: '描述订单从下单到完成的业务状态变化',
    subject: 'biz:ec_order',
    states: ['待支付', '已支付'],
    transitions: [{from: '待支付', to: '已支付', event: '支付成功'}],
  });
});

test('manual ontology form reports incomplete identity, lifecycle, action and metric contracts', () => {
  assert.deepEqual(definitionGaps('identity', {description: '身份'}), ['所属对象', '身份键', '适用范围']);
  assert.deepEqual(definitionGaps('lifecycle', {description: '生命周期', subject: 'biz:order', states: ['待支付']}), ['状态转换']);
  assert.deepEqual(definitionGaps('action', {
    description: '生成查询方案', subject: 'biz:order', execution_level: 'plan_only',
  }), ['至少一个执行前提', '至少一个动作输入字段及类型', '至少一个动作输出字段及类型']);
  assert.deepEqual(definitionGaps('metric', {description: 'GMV', unit: '元', grain: ['order_id']}), ['统计时间', 'NULL 处理规则']);
});

test('action form converts field rows into readable input and output contracts', () => {
  assert.deepEqual(buildDefinition('action', {
    description: '生成经审核的订单查询方案',
    subject: 'biz:ec_order',
    preconditions: ['指标已审核'],
    inputs: [{name: 'start_date', type: 'date'}],
    outputs: [{name: 'plan_id', type: 'string'}],
    execution_level: 'plan_only',
  }), {
    description: '生成经审核的订单查询方案',
    subject: 'biz:ec_order',
    preconditions: ['指标已审核'],
    inputs: {start_date: 'date'},
    outputs: {plan_id: 'string'},
    execution_level: 'plan_only',
  });
});

test('已生成的动作定义可提交，SQL指标与列候选不会变成对象', async () => {
  const {candidateForm} = await import('../src/governedOntologyForm.ts');
  const values = {description:'生成日报',subject:'biz:orders',preconditions:['通过审核'],inputs:[{name:'day',type:'date'}],outputs:[{name:'plan',type:'string'}],execution_level:'plan_only'};
  assert.deepEqual(definitionGaps('action', buildDefinition('action', values)), []);
  assert.equal(candidateForm({kind:'sql_attribute',semantic_id:'GMV',payload:{name:'GMV'}}).kind, 'metric');
  const column = candidateForm({kind:'column_attribute',semantic_id:'order_amt',payload:{name:'成交额',column_id:'dws.order.order_amt'}});
  assert.equal(column.kind, 'property');
  assert.equal(column.field,'order_amt');
  assert.equal(column.nullable,undefined);
  assert.equal(column.description, undefined);
});
