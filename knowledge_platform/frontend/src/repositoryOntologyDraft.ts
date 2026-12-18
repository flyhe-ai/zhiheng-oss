type Json = Record<string, any>;

const normalize = (value: unknown) => String(value || '').trim().toLowerCase();

function sqlLocator(path: string, observation: Json, table: string): string {
  const lines = observation.start_line === observation.end_line
    ? observation.start_line : `${observation.start_line}–${observation.end_line}`;
  return `${path}:${lines} · ${table}`;
}

export function revisionEvidenceBlock(evidence: Json): Json {
  if (evidence.source_type === 'git_sql') {
    return {
      id: evidence.evidence_id,
      locator: sqlLocator(evidence.path, evidence.observation, evidence.table),
      metadata_only: true,
      commit: evidence.commit,
    };
  }
  return { id: evidence.evidence_id, locator: evidence.locator, text: evidence.quote };
}

export function isApprovedEntityHead(selected: Json, approvedHead: Json | undefined): boolean {
  return !!selected && selected.kind === 'entity' && selected.state === 'approved' &&
    !!approvedHead && approvedHead.kind === 'entity' && approvedHead.state === 'approved' &&
    selected.semantic_id === approvedHead.semantic_id && selected.id === approvedHead.id;
}

export function findExactPropertyObservation(
  field: string,
  candidate: Json,
  observations: Json[],
  physicalTable: string,
): Json | undefined {
  if (!physicalTable || !candidate || candidate.kind !== 'property') return undefined;
  const citedIds = new Set<string>(candidate.evidence_ids || []);
  const eligible = observations.filter((observation) => {
    if (!citedIds.has(observation.id)) return false;
    if (observation.kind === 'column_declaration') {
      return normalize(observation.write_table) === normalize(physicalTable) &&
        normalize(observation.column) === normalize(field);
    }
    if (observation.kind === 'projection') {
      return normalize(observation.write_table) === normalize(physicalTable) &&
        normalize(observation.target_column) === normalize(field) &&
        observation.target_column_binding === 'explicit_position' &&
        observation.resolution !== 'unresolved';
    }
    return false;
  });
  return eligible.length === 1 ? eligible[0] : undefined;
}

export function buildRepositoryPropertyPrefill(
  field: string,
  observation: Json,
  runId: string,
  commit: string,
  entity: Json,
): Json {
  const entityKey = String(entity.semantic_id || '').replace(/^biz:/, '');
  const fieldKey = String(field).toLowerCase().replace(/[^a-z0-9_.-]+/g, '_');
  const evidenceId = `repoev:${runId}:${observation.id}`;
  return {
    field,
    observation,
    runId,
    commit,
    entity,
    values: {
      kind: 'property',
      semantic_id: `biz:${`${entityKey}_${fieldKey}`.slice(0, 100)}`,
      name: field,
      description: undefined,
      subject: entity.semantic_id,
      table: observation.write_table,
      field,
      data_type: observation.kind === 'column_declaration' ? observation.data_type : undefined,
      nullable: undefined,
      evidence_ids: [evidenceId],
    },
    evidence: {
      id: evidenceId,
      locator: sqlLocator(observation.path, observation, observation.write_table),
      commit,
      metadata_only: true,
    },
  };
}

export async function runRepositoryDraftAction(
  action: 'prefill' | 'save',
  saveDraft: () => Promise<unknown> | unknown,
): Promise<boolean> {
  if (action !== 'save') return false;
  await saveDraft();
  return true;
}

export function repositoryBindingMatches(expected: Json, values: Json): boolean {
  if (!expected?.values || !values || values.kind !== 'property') return false;
  const evidence = values.evidence_ids;
  const expectedEvidence = expected.values.evidence_ids;
  return values.subject === expected.values.subject &&
    values.table === expected.values.table && values.field === expected.values.field &&
    Array.isArray(evidence) && Array.isArray(expectedEvidence) && evidence.length === expectedEvidence.length &&
    evidence.every((id: string) => expectedEvidence.includes(id));
}


export function repositoryPropertyEntryBlock(approvedHead: boolean, hasExactEvidence: boolean, runState: string, hasEntryHandler: boolean) {
  if (!approvedHead) return { title: '父对象待审核，暂不可预填', description: '请先审核当前实体修订，或打开该实体当前已审核的修订。' };
  if (runState !== 'candidates') return { title: '候选运行当前不可用于预填', description: '请刷新运行状态，并仅使用有效的待核验候选。' };
  if (!hasExactEvidence) return { title: '字段证据不足，暂不可预填', description: '仅接受当前实体物理表上的精确字段声明，或明确匹配该表与目标字段的投影。' };
  if (!hasEntryHandler) return { title: '当前无修订草稿入口', description: '请从本体治理中手工整理属性。' };
  return null;
}
