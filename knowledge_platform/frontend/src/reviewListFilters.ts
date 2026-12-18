import {revisionLiveLabel, type LiveSnapshot} from './liveRevisionState.ts';

type Row = Record<string, any>;

function normalized(text: string) {
  return text.normalize('NFKC').trim().toLowerCase();
}

function includesTerm(term: string, fields: unknown[]) {
  return !term || fields.some(value => typeof value === 'string' && normalized(value).includes(term));
}

export function filterRevisions(rows: Row[], query: string, state: string, liveState: string, live: LiveSnapshot | null) {
  const term = normalized(query);
  return rows.filter(row => (!state || row.state === state)
    && (!liveState || revisionLiveLabel(row, live) === liveState)
    && includesTerm(term, [row.name, row.semantic_id, row.id]));
}

export function filterCandidates(rows: Row[], query: string, state: string) {
  const term = normalized(query);
  return rows.filter(row => (!state || row.state === state) && includesTerm(term, [
    row.payload?.name, row.semantic_id, row.id, row.batch_id, row.source_document_name,
    row.evidence?.source_name, row.evidence?.source_revision,
  ]));
}
