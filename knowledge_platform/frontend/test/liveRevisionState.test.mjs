import test from 'node:test';
import assert from 'node:assert/strict';
import {readLiveSnapshot,revisionLiveLabel,entitySwitchImpact} from '../src/liveRevisionState.ts';

const item=(id,name)=>({semantic_id:id,name,revision_id:id+'_v1',content_hash:'h1',kind:'entity'});
const v1=item('demopay','示例支付'), tob=item('tob','TOB');
const snapshot=(items)=>({active_release:'demo',generation:3,items});
const releaseRecord=r=>({id:r.semantic_id,name:r.name,governed_revision:r.revision_id,governed_hash:r.content_hash,kind:r.kind});

test('labels follow exact active revision identity through rollback and reactivation',()=>{
  const row={id:tob.revision_id,semantic_id:tob.semantic_id,content_hash:tob.content_hash,state:'approved'};
  assert.deepEqual([[v1,tob],[v1],[v1,tob]].map(items=>revisionLiveLabel(row,snapshot(items))),['已上线','当前可见版本未收录','已上线']);
  assert.equal(revisionLiveLabel({...row,id:'new'},snapshot([tob])),'其他修订已上线');
  assert.equal(revisionLiveLabel({...row,content_hash:'mismatch'},snapshot([tob])),'上线状态未知');
  assert.equal(revisionLiveLabel(row,null),'上线状态未知');
});
test('rejects missing live catalog and malformed item, accepts empty activation',()=>{
  assert.throws(()=>readLiveSnapshot({items:[]}));
  assert.throws(()=>readLiveSnapshot(snapshot([{}])));
  assert.deepEqual(readLiveSnapshot({items:[],generation:0,active_release:null}).items,[]);
});
test('computes removal, reinstatement and revision substitution without confusing reference records',()=>{
  const reference={id:'tob',name:'TOB',kind:'entity'};
  assert.deepEqual(entitySwitchImpact(snapshot([tob,v1]),[reference,releaseRecord(v1)]),{added:[],removed:['TOB'],changed:[]});
  assert.deepEqual(entitySwitchImpact(snapshot([v1]),[releaseRecord(tob),{...releaseRecord(v1),governed_hash:'h2'}]),{added:['TOB'],removed:[],changed:['示例支付']});
});

test('published details require the exact authorized revision, hash, kind and active generation',async()=>{
  const {matchesLiveDetail}=await import('../src/liveRevisionState.ts');
  const start=snapshot([v1]), detail={state:'approved',semantic_id:v1.semantic_id,id:v1.revision_id,kind:v1.kind,content_hash:v1.content_hash};
  assert.equal(matchesLiveDetail(start,start,v1,detail),true);
  for(const patch of [{state:'draft'},{semantic_id:'tob'},{id:'newer-approved'},{kind:'rule'},{content_hash:'drift'}])
    assert.equal(matchesLiveDetail(start,start,v1,{...detail,...patch}),false);
  for(const patch of [{generation:4},{active_release:'other'},{items:[]},{items:[{...v1,content_hash:'drift'}]}])
    assert.equal(matchesLiveDetail(start,{...start,...patch},v1,detail),false);
});
