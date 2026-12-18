import test from 'node:test';
import assert from 'node:assert/strict';
import {linkedEntityRevisions, propertyTabLabel} from '../src/entityRevisionTabs.ts';

const entity={kind:'entity',semantic_id:'biz:a',name:'同名'};
const peer={...entity,semantic_id:'biz:b'};
const item=(kind,id,refs)=>({kind,semantic_id:'biz:'+id,revision_id:'rev-'+id,name:'同名',entity_refs:refs});

test('实体按当前清单的显式直接引用定位五类修订，按类型入页且保留同名行及其精确修订号',()=>{
  const current=[entity,peer,item('identity','owner',['biz:a']),item('property','field-a',['biz:a']),
    item('property','field-b',['biz:a']),item('rule','rule',['biz:a','biz:b']),item('lifecycle','life',['biz:a']),
    item('action','action',['biz:a']),item('relation','relation',['biz:a']),item('metric','metric',['biz:a']),
    {...item('action','other',['biz:b']),depends_on:['biz:a']},item('rule','legacy',undefined)];
  const byTab=linkedEntityRevisions(entity.semantic_id,current);
  assert.deepEqual([...byTab].map(([tab,items])=>[tab,items.map(i=>i.revision_id)]),[
    ['definition',['rev-owner']],['properties',['rev-field-a','rev-field-b']],['constraints',['rev-rule','rev-life']],
    ['actions',['rev-action']],
  ]);
  assert.deepEqual(linkedEntityRevisions('biz:a',current.filter(r=>r!==entity)),new Map());
  assert.deepEqual(linkedEntityRevisions('biz:a',[entity,item('property','field-b',['biz:b'])]),new Map());
});

test('原属性标签兼容，字段、组和独立修订分别计数',()=>{
  const counts={reference:0,fields:0,attributes:0,groups:0,revisions:0};
  assert.equal(propertyTabLabel('属性 16',counts),'属性 16');
  assert.equal(propertyTabLabel('属性 0',{...counts,revisions:2}),'属性 0 个字段 · 2 条独立修订');
  assert.equal(propertyTabLabel('属性 2',{...counts,reference:2,fields:1,groups:3,revisions:1}),
    '属性 2 个来源字段 · 1 个修订字段 · 3 个属性组 · 1 条独立修订');
});
