import test from 'node:test';
import assert from 'node:assert/strict';
import {filterCandidates, filterRevisions} from '../src/reviewListFilters.ts';

const old = {id:'ont_v1', semantic_id:'biz:order', name:'商城订单', state:'approved', content_hash:'hash-1'};
const draft = {...old, id:'ont_v2', name:'TOB 订单', state:'draft', content_hash:'hash-2'};
const catalog = {active_release:'sem_1', generation:3, items:[
  {semantic_id:old.semantic_id, revision_id:old.id, content_hash:old.content_hash, name:old.name, kind:'entity'}
]};

test('名称、稳定 ID 和修订 ID 可单独查找，可组合审核状态和上线状态', () => {
  const rows = [draft, old];
  assert.deepEqual(filterRevisions(rows, ' ＴＯＢ ', '', '', catalog), [draft]);
  assert.deepEqual(filterRevisions(rows, 'BIZ:ORDER', 'approved', '已上线', catalog), [old]);
  assert.deepEqual(filterRevisions(rows, 'ONT_V2', 'draft', '其他修订已上线', catalog), [draft]);
  assert.deepEqual(filterRevisions(rows, '不存在', '', '', catalog), []);
  assert.deepEqual(filterRevisions(rows, '', '', '', catalog), rows);
});

test('版本读取失败、摘要不符与成功读取空清单分别处理', () => {
  const rows = [old];
  assert.deepEqual(filterRevisions(rows, '', '', '上线状态未知', null), rows);
  assert.deepEqual(filterRevisions([{...old, content_hash:'changed'}], '', '', '已上线', catalog), []);
  assert.deepEqual(filterRevisions(rows, '', '', '当前可见版本未收录', {...catalog,items:[]}), rows);
  assert.deepEqual(filterRevisions(rows, '', '', '当前未上线', {active_release:null,generation:0,items:[]}), rows);
});

test('在指定可见范围查候选、来源、修订版本，清空保留传入范围', () => {
  const row = {id:'candidate-1', batch_id:'batch-1', semantic_id:'sales', payload:{name:'销售额'},
    source_document_name:'卡片.json', evidence:{source_name:'销售看板',source_revision:'rev-1'}, state:'pending'};
  const other = {...row, id:'candidate-2', batch_id:'batch-2', evidence:{source_revision:'rev-2'}, state:'approved'};
  for(const query of ['ＣＡＮＤＩＤＡＴＥ-１','batch-1','SALES','销售额','卡片.json',' 销售看板 ','rev-1']){
    assert.deepEqual(filterCandidates([row,other],query,'pending'),[row]);
  }
  assert.deepEqual(filterCandidates([row], 'rev-2', ''), []);
  assert.deepEqual(filterCandidates([row,other], 'rev-2', 'approved'), [other]);
  assert.deepEqual(filterCandidates([row,other], '', 'rejected'), []);
  assert.deepEqual(filterCandidates([row], '', ''), [row]);
});
