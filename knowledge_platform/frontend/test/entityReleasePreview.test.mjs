import test from 'node:test';
import assert from 'node:assert/strict';
import {checkEntityRelease} from '../src/entityReleasePreview.ts';

const entity={id:'revision1',semantic_id:'biz:order',content_hash:'r1'};
const record={id:entity.semantic_id,kind:'entity',governed_revision:'revision1',governed_hash:'r1'};
const metric={id:'gmv',kind:'metric',query_contract:{keys:['a','b']}};
const base={records:[metric]},online={records:[record,metric]};

test('only the exact entity can be added to or removed from the base',()=>{
  assert.equal(checkEntityRelease(base,online,entity,'online'),1);
  assert.equal(checkEntityRelease(online,base,entity,'offline'),1);
  assert.throws(()=>checkEntityRelease(online,online,entity,'online'));
  assert.throws(()=>checkEntityRelease(online,base,{...entity,content_hash:'wrong'},'offline'));
});
test('preview rejects unrelated changes including hidden metric definitions',()=>{
  assert.throws(()=>checkEntityRelease(base,{records:[record,{...metric,query_contract:{keys:['b','a']}}]},entity,'online'));
  assert.throws(()=>checkEntityRelease({...base,filtered_by_access:true},online,entity,'online'));
  assert.throws(()=>checkEntityRelease(base,{records:[record,metric,{id:'parcel'}]},entity,'online'));
});

test('a property update must replace only the exact pinned revision',()=>{
  const previous={...record,kind:'property'};
  const revised={...entity,kind:'property',id:'revision2',content_hash:'r2'};
  const current={...previous,governed_revision:revised.id,governed_hash:revised.content_hash};
  const before={records:[previous,metric]}, after={records:[current,metric]};
  assert.equal(checkEntityRelease(before,after,revised,'update','revision1'),1);
  assert.throws(()=>checkEntityRelease(before,after,revised,'update','other'));
  assert.throws(()=>checkEntityRelease(before,after,{...revised,kind:'relation'},'update','revision1'));
  assert.throws(()=>checkEntityRelease(before,after,revised,'online'));
});
