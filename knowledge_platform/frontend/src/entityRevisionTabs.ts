import type {LiveRevision} from './liveRevisionState';

const sections = new Map([
  ['property', 'properties'], ['identity', 'definition'], ['lifecycle', 'constraints'],
  ['rule', 'constraints'], ['action', 'actions'],
]);

export function linkedEntityRevisions(entityId: string, visible: LiveRevision[]) {
  const result = new Map<string, LiveRevision[]>();
  if (!visible.some(row => row.kind === 'entity' && row.semantic_id === entityId)) return result;
  for (const row of visible) {
    const section = sections.get(row.kind);
    if (!section || !Array.isArray(row.entity_refs) || !row.entity_refs.includes(entityId)) continue;
    const existing = result.get(section);
    if (existing) existing.push(row);
    else result.set(section, [row]);
  }
  return result;
}

export function propertyTabLabel(base: string, counts: {
  reference: number; fields: number; attributes: number; groups: number; revisions: number;
}) {
  if (!counts.revisions) return base;
  const parts = [
    counts.reference && counts.reference + ' 个来源字段',
    counts.fields && counts.fields + ' 个修订字段',
    counts.attributes && counts.attributes + ' 项内嵌属性',
    counts.groups && counts.groups + ' 个属性组',
  ].filter(Boolean);
  if (!parts.length) parts.push('0 个字段');
  return '属性 ' + [...parts, counts.revisions + ' 条独立修订'].join(' · ');
}
