import assert from 'node:assert/strict';
import test from 'node:test';
import {buildGovernanceView, candidateLane, candidateRisk, sourceChangeRows} from '../src/ontologyGovernanceView.mjs';

test('Auto Ontology imports remain outside the SQL/DDL/catalog governance lane', () => {
  const item = {kind:'column_attribute', state:'pending', evidence:{source_name:'Auto Ontology model export'}};
  assert.equal(candidateLane(item), 'out_of_scope');
  assert.equal(candidateRisk(item), 'separate');
});

test('only source-bound database and SQL metadata observations can enter a technical batch lane', () => {
  const item = {kind:'warehouse_column', state:'pending', evidence:{source_type:'database_metadata'}};
  const semantic = {kind:'doc_relation', state:'pending', evidence:{source_name:'订单流程说明'}};
  assert.equal(candidateLane(item), 'warehouse_parser');
  assert.equal(candidateRisk(item), 'technical_batch');
  assert.equal(candidateLane(semantic), 'business_document');
  assert.equal(candidateRisk(semantic), 'business_review');
});

test('source changes retain source, run and snapshot identity for review', () => {
  const rows = sourceChangeRows([{id:'src1',name:'电商数仓'}], [
    {id:'run1',source_id:'src1',state:'succeeded',created:100,revision_id:'rev1',changes:[
      {key:'table-orders',state:'changed',before:{sha256:'old'},after:{sha256:'new'}},
    ]},
  ]);
  assert.deepEqual(rows[0], {key:'table-orders',state:'changed',before:{sha256:'old'},after:{sha256:'new'},row_id:'run1:table-orders:0',source_id:'src1',source_name:'电商数仓',run_id:'run1',run_state:'succeeded',created:100,revision_id:'rev1'});
});

test('source change overview keeps only the latest difference per source object', () => {
  const rows = sourceChangeRows([{id:'src1',name:'电商数仓'}], [
    {id:'run-new',source_id:'src1',state:'succeeded',created:200,revision_id:'rev-new',changes:[{key:'card-9004.json',state:'changed',after:{sha256:'new'}}]},
    {id:'run-old',source_id:'src1',state:'succeeded',created:100,revision_id:'rev-old',changes:[{key:'card-9004.json',state:'changed',after:{sha256:'old'}}]},
  ]);
  assert.equal(rows.length,1);
  assert.equal(rows[0].run_id,'run-new');
  assert.equal(rows[0].revision_id,'rev-new');
});

test('overview distinguishes collected sources, candidates, revisions and release, without claiming YAML diff exists', () => {
  const view = buildGovernanceView({
    sources:[{id:'src1',enabled:true}],
    runs:[{id:'run1',source_id:'src1',state:'succeeded',created:2,summary:{changed:1},changes:[{key:'orders',state:'changed'}]}],
    candidates:[
      {kind:'doc_relation',state:'pending',evidence:{source_name:'流程文档'}},
      {kind:'column_attribute',state:'pending',evidence:{source_name:'Auto Ontology export'}},
    ],
    revisions:[{state:'draft'},{state:'approved'}],
    status:{active_release:'sem_1',generation:3},
  });
  assert.equal(view.sourceCount,1);
  assert.equal(view.recentChanges.length,1);
  assert.equal(view.documentCandidates.length,1);
  assert.equal(view.excludedCandidates.length,1);
  assert.equal(view.pendingRevisions.length,1);
  assert.equal(view.approvedRevisions.length,1);
  assert.equal(view.activeRelease,'sem_1');
  assert.equal(view.yamlDiffConnected,false);
  assert.equal(view.steps.find((step)=>step.id==='yaml').state,'not_connected');
});
