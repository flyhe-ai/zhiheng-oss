import {strict as assert} from 'node:assert';
import test from 'node:test';
import {readDemopayProperties} from '../src/demopayPropertyRows.ts';

const table='dwd_ec.test_order';
const groups=['订单：order_id、sku_id','支付：payment_event_id、order_id','类目：category_level1/2/3',
  '时间：源库 created_at 入库时间','敏感属性：registered_mobile 为敏感字段，禁止普通日志或样例导出'];
const evidence=[
  {evidence_id:'a', locator:'行 10–17',quote:`CREATE TABLE IF NOT EXISTS dwd_ec.test_order (
    order_id string COMMENT '订单编号'
   ,pay_amount decimal(10, 2) COMMENT '支付金额'
   ,event_type string COMMENT '事件类型：A 表示创建'
   ,incomplete string COMMENT '字段未截全`},
  {quote:`CREATE TABLE IF NOT EXISTS ods.other (
    wrong string COMMENT '别的表'`},
  {quote:'说明里提到 created_at。'},
];

test('合并同名字段并只呈现目标表完整的 DDL 声明',()=>{
  const rows=readDemopayProperties({physical_table:table,attribute_groups:groups},evidence);
  assert.equal(rows.table,table);
  assert.deepEqual(rows.fields.map(row=>row.field),['order_id','sku_id','payment_event_id','registered_mobile','pay_amount','event_type']);
  const order=rows.fields[0];
  assert.equal(order.label,'订单编号');
  assert.equal(order.ddl.evidenceId,'a');
  assert.equal(order.ddl.locator,'行 10–17');
  assert.equal(order.ddl.type,'string');
  assert.deepEqual(order.groups,[groups[0],groups[1]]);
  assert.equal(rows.fields.find(r=>r.field==='event_type').label,'事件类型');
  assert.equal(rows.fields.find(r=>r.field==='pay_amount').ddl.type,'decimal(10, 2)');
});

test('保留原始分组与敏感说明，提及与缩写不推定为物理字段',()=>{
  const rows=readDemopayProperties({physical_table:table,attribute_groups:groups},[]);
  assert.deepEqual(rows.groups,groups);
  assert.deepEqual(rows.fields.find(r=>r.field==='registered_mobile').groups,[groups[4]]);
  assert.equal(rows.fields.find(r=>r.field==='payment_event_id').ddl,undefined);
  assert.equal(rows.fields.find(r=>r.field==='payment_event_id').label,'支付事件 ID');
  assert(!rows.fields.some(r=>r.field.startsWith('category_')||r.field==='created_at'));
});

test('缺失表、非属性数据和建表后的其它 SQL 均不会引入字段',()=>{
  assert.deepEqual(readDemopayProperties({},evidence).fields,[]);
  const quote="CREATE TABLE dwd_ec.test_order (\n x string COMMENT 'X'\n)\n ,wrong int COMMENT '误入'";
  assert.deepEqual(readDemopayProperties({physical_table:table,attribute_groups:[null,{}]},[{quote}]).fields.map(f=>f.field),['x']);
});
