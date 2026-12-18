import assert from 'node:assert/strict';
import test from 'node:test';
import {fieldOptions, identityComparison, selectedJoins, rightSourceLabel, declaredLinksForField} from '../src/repositoryJoinReviewView.ts';

test('only columns declared on the selected target may be selected', () => {
  const table = 'dwd.orders';
  const target = {write_table: table, kind:'column_declaration',column:'order_sku_id'};
  assert.deepEqual(fieldOptions({target_table:table,observations:[target,target,
    {...target,write_table:'ods.items',column:'id'},{...target,kind:'projection',column:'item_id'}]}),['order_sku_id']);
});

test('identity comparison keeps tenant and partition omissions visible', () => {
  assert.deepEqual(identityComparison(['tenant_id','order_sku_id','dt'],['order_sku_no','order_sku_id']),
    {shared:['order_sku_id'],omitted:['tenant_id','dt'],added:['order_sku_no']});
});

test('join filters rely on verified lineage classification even when aliases coincide', () => {
  const joins = ['source_key','other','unresolved'].map(match=>({match,right_alias:'order_sku_id'}));
  assert.deepEqual(selectedJoins(joins,'source_key'),[joins[0]]);
  assert.deepEqual(selectedJoins(joins,'unresolved'),[joins[2]]);
  assert.deepEqual(selectedJoins(joins,'all'),joins);
});

test('a source key names a declaration to review without endorsing any join', () => {
  const links=[{source_keys:['tenant','id']},{source_keys:['alias_id'],target_keys:['id']}];
  assert.deepEqual(declaredLinksForField(links,'id'),[links[0]]);
});

test('coalesces reversed key pairs, keeps key line evidence, excludes incomplete and grouped links', async () => {
  const {physicalMappings} = await import('../src/repositoryJoinReviewView.ts');
  const a={origin:{table:'ods.a',column:'id'}}, b={origin:{table:'ods.b',column:'item_id'}};
  const row=(left,right,line,assessment='distinct_endpoints')=>({match:'source_key',path:'dwd.sql',assessment,
    pairs:[{left,right,line,focus:true}]});
  assert.deepEqual(physicalMappings([row(a,b,10),row(b,a,20),row(a,b,30,'grouped_return'),
    row(a,{},40),row(a,a,50)]),[{endpoints:['ods.a.id','ods.b.item_id'],evidence:new Set(['dwd.sql:10','dwd.sql:20'])}]);
});

test('right-side label depends on tables and grouping instead of the SQL alias', () => {
  assert.equal(rightSourceLabel({right_alias:'w'}), '');
  const grouped={right_alias:'renamed',right_shape:'grouped',right_sources:[
    'ods_ec_saas.ods_fdm_order_waybill_items','ods_ec_saas.ods_fdm_order_waybills']};
  assert.equal(rightSourceLabel(grouped),'订单运单汇总');
  assert.equal(rightSourceLabel({...grouped,right_shape:'rows'}),'');
});
