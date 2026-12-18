type Row = Record<string, any>;
export type LiveRevision = {
  semantic_id:string; revision_id:string; content_hash:string; name:string; kind:string; reference_asset_id?:string; reference_model_hash?:string; search_terms?:string[];
  entity_refs?:string[];
  relation_endpoints?:{source:string; target:string};
};
export type LiveSnapshot = {active_release:string|null; generation:number; items:LiveRevision[]};

export function readLiveSnapshot(value:Row):LiveSnapshot {
  if (!value || !(value.active_release===null || typeof value.active_release==='string') ||
      !Number.isSafeInteger(value.generation) || !Array.isArray(value.items) ||
      (!value.active_release && value.items.length) || value.items.some((r:Row) =>
        !r || ['semantic_id','revision_id','content_hash','name','kind'].some(k=>typeof r[k]!=='string' || !r[k]))) {
    throw new Error('当前发布的修订清单格式有误，请刷新治理状态。');
  }
  return {active_release:value.active_release,generation:value.generation,items:value.items};
}

export function revisionLiveLabel(revision:Row, snapshot:LiveSnapshot|null) {
  if (!snapshot) return '上线状态未知';
  const item=snapshot.items.find(r=>r.semantic_id===revision.semantic_id);
  if (!item) return snapshot.active_release ? '当前可见版本未收录' : '当前未上线';
  if (item.revision_id!==revision.id) return '其他修订已上线';
  return item.content_hash===revision.content_hash ? '已上线' : '上线状态未知';
}

export function entitySwitchImpact(current:LiveSnapshot, target:Row[]) {
  const live=new Map(current.items.filter(item=>item.kind==='entity').map(item=>[item.semantic_id,item]));
  const next=new Map(target.filter(row=>row.kind==='entity'&&row.governed_revision)
    .map(row=>[row.id,row]));
  const added:string[]=[], removed:string[]=[], changed:string[]=[];
  for (const [id,item] of live) {
    const replacement=next.get(id);
    if (!replacement) removed.push(item.name);
    else if (replacement.governed_revision!==item.revision_id || replacement.governed_hash!==item.content_hash)
      changed.push(replacement.name);
  }
  for (const [id,row] of next) if (!live.has(id)) added.push(row.name);
  return {added,removed,changed};
}

// A newer approved head can coexist with an older live revision. Bind details to the
// same release generation and authorized record that opened the detail view.
export function matchesLiveDetail(opened:LiveSnapshot, refreshed:LiveSnapshot, selected:LiveRevision, detail:Row) {
  return !!opened.active_release && opened.active_release===refreshed.active_release &&
    opened.generation===refreshed.generation && detail.state==='approved' &&
    selected.semantic_id===detail.semantic_id && selected.kind===detail.kind &&
    selected.revision_id===detail.id && selected.content_hash===detail.content_hash &&
    refreshed.items.some(item=>item.semantic_id===selected.semantic_id && item.kind===selected.kind &&
      item.revision_id===selected.revision_id && item.content_hash===selected.content_hash);
}
