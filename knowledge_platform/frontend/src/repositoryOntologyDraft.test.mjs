import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildRepositoryPropertyPrefill,
  findExactPropertyObservation,
  isApprovedEntityHead,
  runRepositoryDraftAction,
  repositoryBindingMatches,
  repositoryPropertyEntryBlock,
  revisionEvidenceBlock,
} from './repositoryOntologyDraft.ts';

const entity = { id: 'rev-1', kind: 'entity', state: 'approved', semantic_id: 'biz:orders' };
const declaration = {
  id: 'obs-1', kind: 'column_declaration', write_table: 'dwd.orders', column: 'order_id',
  data_type: 'string', path: 'models/orders.sql', start_line: 4, end_line: 4,
};
const cited = { kind: 'property', evidence_ids: ['obs-1'] };

test('requires the selected entity to be the approved head', () => {
  assert.equal(isApprovedEntityHead({ ...entity, state: 'draft' }, entity), false);
  assert.equal(isApprovedEntityHead(entity, { ...entity, id: 'rev-2' }), false);
  assert.equal(isApprovedEntityHead(entity, entity), true);
});

test('accepts only an exact declaration on the selected entity physical table', () => {
  assert.equal(findExactPropertyObservation('order_id', cited, [declaration], 'dwd.orders'), declaration);
  assert.equal(findExactPropertyObservation('order_id', cited, [declaration], 'dwd.order_items'), undefined);
  assert.equal(findExactPropertyObservation('other_field', cited, [declaration], 'dwd.orders'), undefined);
});

test('accepts projections only with explicit matching target table and target column', () => {
  const projection = {
    id: 'obs-2', kind: 'projection', write_table: 'dwd.orders', target_column: 'order_id',
    target_column_binding: 'explicit_position', resolution: 'explicit_references_only',
  };
  assert.equal(findExactPropertyObservation('order_id', { ...cited, evidence_ids: ['obs-2'] }, [projection], 'dwd.orders'), projection);
  assert.equal(findExactPropertyObservation('order_id', { ...cited, evidence_ids: ['obs-2'] }, [{ ...projection, resolution: 'unresolved' }], 'dwd.orders'), undefined);
  assert.equal(findExactPropertyObservation('order_id', { ...cited, evidence_ids: ['obs-2'] }, [{ ...projection, write_table: undefined, table: 'dwd.orders' }], 'dwd.orders'), undefined);
  assert.equal(findExactPropertyObservation('order_id', { ...cited, evidence_ids: ['obs-2'] }, [{ ...projection, target_column: undefined }], 'dwd.orders'), undefined);
});

test('prefill is metadata-only and only explicit save invokes draft creation', async () => {
  let writes = 0;
  const prefill = buildRepositoryPropertyPrefill('order_id', declaration, 'run-1', 'abcdef123456', entity);
  assert.equal(writes, 0);
  assert.equal(prefill.values.subject, entity.semantic_id);
  assert.equal(prefill.values.semantic_id, 'biz:orders_order_id');
  assert.equal(prefill.values.data_type, 'string');
  assert.equal(prefill.values.nullable, undefined);
  assert.deepEqual(prefill.values.evidence_ids, ['repoev:run-1:obs-1']);
  assert.equal(prefill.evidence.metadata_only, true);
  assert.equal(prefill.evidence.quote, undefined);
  assert.equal(await runRepositoryDraftAction('prefill', () => { writes += 1; }), false);
  assert.equal(writes, 0);
  assert.equal(await runRepositoryDraftAction('save', () => { writes += 1; }), true);
  assert.equal(writes, 1);
});


test('rejects form mutations that detach repo evidence from its property binding', () => {
  const expected = { values: { kind: 'property', subject: 'biz:orders', table: 'dwd.orders', field: 'order_id', evidence_ids: ['repoev:run-1:obs-1'] } };
  const unchanged = { ...expected.values };
  assert.equal(repositoryBindingMatches(expected, unchanged), true);
  assert.equal(repositoryBindingMatches(expected, { ...unchanged, kind: 'entity' }), false);
  assert.equal(repositoryBindingMatches(expected, { ...unchanged, table: 'dwd.other' }), false);
  assert.equal(repositoryBindingMatches(expected, { ...unchanged, field: 'other_id' }), false);
  assert.equal(repositoryBindingMatches(expected, { ...unchanged, evidence_ids: ['document-block'] }), false);
});


test('shows the parent-head block separately from missing field evidence', () => {
  assert.deepEqual(repositoryPropertyEntryBlock(false, true, 'candidates', true), {
    title: '父对象待审核，暂不可预填', description: '请先审核当前实体修订，或打开该实体当前已审核的修订。',
  });
  assert.deepEqual(repositoryPropertyEntryBlock(true, false, 'candidates', true), {
    title: '字段证据不足，暂不可预填', description: '仅接受当前实体物理表上的精确字段声明，或明确匹配该表与目标字段的投影。',
  });
  assert.equal(repositoryPropertyEntryBlock(true, true, 'candidates', true), null);
});

test('SQL evidence keeps its file locator after save and document evidence keeps its excerpt', () => {
  const { evidence } = buildRepositoryPropertyPrefill('order_id', declaration, 'run', 'abc', entity);
  assert.deepEqual(revisionEvidenceBlock({
    evidence_id: evidence.id, source_type: 'git_sql', table: declaration.write_table,
    path: declaration.path, observation: declaration, commit: 'abc',
  }), evidence);
  assert.equal(evidence.locator, 'models/orders.sql:4 · dwd.orders');
  assert.deepEqual(revisionEvidenceBlock({ evidence_id: 'doc', locator: '第 1 页', quote: '订单号' }),
    { id: 'doc', locator: '第 1 页', text: '订单号' });
});
