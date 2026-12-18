const OUT_OF_SCOPE_SOURCE = /auto[\s_-]*ontology|nvidia[\s_-]*auto/i;
const TECHNICAL_KINDS = new Set(['column_attribute', 'warehouse_column', 'metadata_field']);
const SEMANTIC_RISK_KINDS = new Set(['term', 'doc_entity', 'doc_relation', 'doc_metric', 'doc_rule', 'doc_action', 'sql_attribute', 'semantic_fk', 'joins', 'foreign_keys']);

export function candidateLane(candidate) {
  const source = String(candidate?.evidence?.source_name || candidate?.evidence?.origin || '');
  if (OUT_OF_SCOPE_SOURCE.test(source)) return 'out_of_scope';
  const sourceType = String(candidate?.evidence?.source_type || candidate?.evidence?.scope || '').toLowerCase();
  if (candidate?.kind?.startsWith('doc_')) return 'business_document';
  if (/database_metadata|sql_ast|ddl/.test(sourceType)) return 'warehouse_parser';
  return 'unclassified';
}

export function candidateRisk(candidate) {
  const lane = candidateLane(candidate);
  if (lane === 'out_of_scope') return 'separate';
  if (lane === 'warehouse_parser' && TECHNICAL_KINDS.has(candidate?.kind)) return 'technical_batch';
  return SEMANTIC_RISK_KINDS.has(candidate?.kind) || lane === 'business_document' ? 'business_review' : 'unclassified';
}

export function sourceChangeRows(sources = [], runs = []) {
  const sourceNames = new Map(sources.map((source) => [source.id, source.name]));
  const rows = [];
  for (const run of runs) {
    for (const [index, change] of (run.changes || []).entries()) {
      rows.push({
        ...change,
        row_id: `${run.id}:${change.key}:${index}`,
        source_id: run.source_id,
        source_name: sourceNames.get(run.source_id) || run.source_id,
        run_id: run.id,
        run_state: run.state,
        created: run.created,
        revision_id: run.revision_id,
      });
    }
  }
  rows.sort((a, b) => (b.created || 0) - (a.created || 0));
  const latestByObject = new Map();
  for (const row of rows) {
    const key = `${row.source_id}:${row.key}`;
    const existing = latestByObject.get(key);
    if (existing) {
          } else {
      latestByObject.set(key, row);
    }
  }
  return [...latestByObject.values()].sort((a, b) => (b.created || 0) - (a.created || 0));
}

export function buildGovernanceView({ sources = [], runs = [], candidates = [], revisions = [], status = null } = {}) {
  const pendingCandidates = candidates.filter((item) => item.state === 'pending');
  const parserCandidates = pendingCandidates.filter((item) => candidateLane(item) === 'warehouse_parser');
  const documentCandidates = pendingCandidates.filter((item) => candidateLane(item) === 'business_document');
  const excludedCandidates = pendingCandidates.filter((item) => candidateLane(item) === 'out_of_scope');
  const unclassifiedCandidates = pendingCandidates.filter((item) => candidateLane(item) === 'unclassified');
  const pendingRevisions = revisions.filter((item) => item.state === 'draft');
  const approvedRevisions = revisions.filter((item) => item.state === 'approved');
  const recentChanges = sourceChangeRows(sources, runs).filter((item) => item.run_state === 'succeeded').slice(0, 20);
  const latestSuccess = runs.find((run) => run.state === 'succeeded');
  const hasActiveRelease = Boolean(status?.active_release);
  return {
    sourceCount: sources.length,
    enabledSourceCount: sources.filter((source) => source.enabled).length,
    successfulRunCount: runs.filter((run) => run.state === 'succeeded').length,
    latestSuccess,
    recentChanges,
    parserCandidates,
    documentCandidates,
    excludedCandidates,
    unclassifiedCandidates,
    pendingRevisions,
    approvedRevisions,
    hasActiveRelease,
    activeRelease: status?.active_release || null,
    generation: status?.generation || 0,
    parserConnected: parserCandidates.length > 0,
    yamlDiffConnected: false,
    steps: [
      { id: 'sources', state: sources.length ? (latestSuccess ? 'complete' : 'configured') : 'empty' },
      { id: 'parser', state: parserCandidates.length ? 'candidate' : 'not_connected' },
      { id: 'review', state: pendingCandidates.length || pendingRevisions.length ? 'pending' : 'clear' },
      { id: 'yaml', state: 'not_connected' },
      { id: 'release', state: hasActiveRelease ? 'active' : 'empty' },
    ],
  };
}
