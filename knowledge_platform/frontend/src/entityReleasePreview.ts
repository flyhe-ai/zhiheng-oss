type Row = Record<string, any>;
export type EntityOperation = 'online' | 'offline' | 'update';

function ordered(value: any): any {
  if (Array.isArray(value)) return value.map(ordered);
  if (value !== null && typeof value === 'object')
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, ordered(value[key])]));
  return value;
}

export function checkEntityRelease(base: Row, next: Row, revision: Row, operation: EntityOperation, pinned?: string | null) {
  if (base.filtered_by_access || next.filtered_by_access || !Array.isArray(base.records) || !Array.isArray(next.records))
    throw new Error('无法核对完整清单，请刷新后重新准备。');
  const before = new Map<string, Row>(base.records.map((r: Row) => [r.id, r]));
  const after = new Map<string, Row>(next.records.map((r: Row) => [r.id, r]));
  if (before.size !== base.records.length || after.size !== next.records.length)
    throw new Error('清单包含重复标识，无法核对。');
  const id = revision.semantic_id;
  const target = (operation === 'offline' ? before : after).get(id);
  if (!target || target.kind !== (revision.kind ?? 'entity') || target.governed_revision !== revision.id || target.governed_hash !== revision.content_hash ||
      (operation === 'offline' && after.has(id)) ||
      (operation === 'online' && before.has(id)) ||
      (operation === 'update' && (!pinned || pinned === revision.id || before.get(id)?.governed_revision !== pinned || before.get(id)?.kind !== target.kind)))
    throw new Error('目标变化与选定的治理修订不符，请重新准备。');
  const others = new Set([...before.keys(), ...after.keys()]);
  others.delete(id);
  for (const key of others) {
    if (JSON.stringify(ordered(before.get(key))) !== JSON.stringify(ordered(after.get(key))))
      throw new Error('清单还改变了其他记录，已阻止此次单条操作。');
  }
  return others.size;
}
