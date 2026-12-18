import {readRevisionCandidates, type DemopayRelation} from './demopayRelationRows.ts';
import type {LiveRevision} from './liveRevisionState';

type Endpoint = {id: string; label: string; kind: string};
export type PublishedRelation = {
  id: string;
  title: string;
  from: Endpoint;
  to: Endpoint;
  edgeLabel: string;
  scope: 'objects' | 'semantics';
} & (
  | {kind: 'candidate'; statement: boolean; candidate: DemopayRelation}
  | {kind: 'live'; revisionId: string}
);

function asset(item: LiveRevision): Endpoint {
  return {id: 'asset:' + item.semantic_id, label: item.name, kind: item.kind};
}

export function publishedRelationRows(
  entityId: string,
  definition: Record<string, unknown>,
  evidence: Record<string, unknown>[],
  visible: LiveRevision[],
): PublishedRelation[] {
  const catalog = new Map(visible.map(item => [item.semantic_id, item]));
  const entity = catalog.get(entityId);
  if (entity?.kind !== 'entity') return [];
  // The SQL comment matcher is specific to the historical Demopay revision's terminology.
  const candidates = readRevisionCandidates(definition, entityId === 'biz:demopay_order' ? evidence : []);
  const rows: PublishedRelation[] = candidates.map(candidate => {
    const statement = !candidate.source || !candidate.target;
    const localRole = (label: string) => ({id: 'role:' + label, label, kind: '候选对象角色'});
    return {
      kind: 'candidate', candidate, statement, scope: 'objects', id: candidate.id, title: candidate.title,
      from: statement ? asset(entity) : localRole(candidate.source),
      to: statement ? {id: 'statement:' + candidate.id, label: candidate.title, kind: '候选说明'} : localRole(candidate.target),
      edgeLabel: statement ? '修订内候选' : '候选' + candidate.verb,
    };
  });
  for (const relation of visible) {
    const endpoints = relation.relation_endpoints;
    if (relation.kind !== 'relation' || !endpoints || (endpoints.source !== entityId && endpoints.target !== entityId)) continue;
    const source = catalog.get(endpoints.source);
    const target = catalog.get(endpoints.target);
    if (!source || !target) continue;
    rows.push({
      kind: 'live', id: 'live:' + relation.semantic_id, title: relation.name, revisionId: relation.revision_id,
      from: asset(source), to: asset(target), edgeLabel: '已上线 · ' + relation.name,
      scope: source.kind === 'entity' && target.kind === 'entity' ? 'objects' : 'semantics',
    });
  }
  return rows;
}

export function publishedRelationGraph(rows: PublishedRelation[]) {
  const nodes = new Map<string, Endpoint>();
  const edges = rows.map(row => {
    nodes.set(row.from.id, row.from);
    nodes.set(row.to.id, row.to);
    return {id: row.id, source: row.from.id, target: row.to.id, label: row.edgeLabel, kind: 'relation', status: row.kind};
  });
  return {nodes: [...nodes.values()], edges};
}
