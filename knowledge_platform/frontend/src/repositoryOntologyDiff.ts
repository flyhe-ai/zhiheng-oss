type Json = Record<string, any>;

const sections: Record<string, string[]> = {
  entity: ['description', 'physical_table', 'source_table', 'identity', 'attribute_groups', 'relationship_candidates', 'business_rules_to_review', 'review_checklist', 'actions'],
  identity: ['identity', 'identity_scope', 'identity_note'],
  property: ['attribute_groups'],
  relation: ['relationship_candidates'],
  rule: ['business_rules_to_review', 'review_checklist'],
  action: ['actions'],
};
const comparableKeys = new Set(['name','field','fields','identity','source','target','relation','relationship','physical_table','source_table','keys','source_keys','target_keys']);

function scalarStrings(value: unknown): string[] {
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') return [String(value)];
  if (Array.isArray(value)) return value.flatMap(scalarStrings);
  if (value && typeof value === 'object') return Object.values(value as Json).flatMap(scalarStrings);
  return [];
}
function comparableValues(value: unknown, key = ''): string[] {
  if (Array.isArray(value)) return value.flatMap((item) => comparableValues(item, key));
  if (value && typeof value === 'object') return Object.entries(value as Json).flatMap(([childKey, child]) => comparableValues(child, childKey));
  if (comparableKeys.has(key.toLowerCase())) return scalarStrings(value);
  return [];
}
function fieldValues(kind: string, definition: Json, selected: Json) {
  let values: unknown[] = [];
  if (kind === 'identity') values = [definition.identity, definition.keys];
  else if (kind === 'property') values = [definition.attribute_groups];
  else if (kind === 'relation') values = [definition.relationship_candidates, definition.keys];
  else if (kind === 'entity') values = [definition.identity, definition.attribute_groups, definition.relationship_candidates, definition.actions, definition.business_rules_to_review];
  else values = [definition[({rule:'business_rules_to_review',action:'actions'} as Json)[kind] || kind]];
  const fields = new Set<string>();
  for (const value of values) scalarStrings(value).forEach((item) => fields.add(item.trim().toLowerCase()));
  for (const item of fieldValuesFromKeys(selected)) fields.add(item);
  return fields;
}
function fieldValuesFromKeys(value: unknown, out = new Set<string>()) {
  if (Array.isArray(value)) value.forEach((item) => fieldValuesFromKeys(item, out));
  else if (value && typeof value === 'object') Object.entries(value as Json).forEach(([key, child]) => {
    if (['field','column','source_column','target_column','output_name','fields','source_keys','target_keys'].includes(key.toLowerCase())) scalarStrings(child).forEach((item) => out.add(item.trim().toLowerCase()));
    else fieldValuesFromKeys(child, out);
  });
  return out;
}

export function compareRepositoryProposal(revision: Json, proposal: Json, observations: Json[]) {
  const definition = revision?.definition || {};
  const relevantKeys = sections[proposal?.kind] || [];
  const current = Object.fromEntries(relevantKeys.filter((key) => definition[key] !== undefined).map((key) => [key, definition[key]]));
  const currentValues = new Set(comparableValues(current).map((value) => value.trim().toLowerCase()).filter(Boolean));
  const currentFields = fieldValues(proposal?.kind, definition, current);
  const candidateTerms = [proposal?.name, ...(proposal?.fields || [])].map((value) => String(value).trim().toLowerCase()).filter(Boolean);
  const matchedTerms = candidateTerms.filter((value) => currentValues.has(value));
  const evidence = (proposal?.evidence_ids || []).map((id: string) => observations.find((item) => item.id === id)).filter(Boolean);
  const unresolvedEvidence = (proposal?.evidence_ids || []).length - evidence.length;
  const candidateFields = (proposal?.fields || []).map((raw: string) => {
    const field = String(raw).trim();
    const normalized = field.toLowerCase();
    const fieldEvidence = evidence.filter((item: Json) => [item.column, item.source_column, item.target_column, item.output_name, ...(item.column_references || []).map((ref: Json) => ref.column)].some((value) => String(value || '').toLowerCase() === normalized));
    const present = currentFields.has(normalized);
    return {field, status: present ? 'already_registered' : 'not_registered', evidence: fieldEvidence, evidenceMissing: !fieldEvidence.length};
  });
  const hasUnknowns = (proposal?.unknowns || []).length > 0;
  const needsBusinessCheck = ['rule', 'action'].includes(proposal?.kind);
  let comparison = '当前修订未发现同名或同字段值';
  if (matchedTerms.length === candidateTerms.length && candidateTerms.length) comparison = '名称与字段值已在当前修订出现';
  else if (matchedTerms.length) comparison = '部分名称或字段值已在当前修订出现';
  return {
    current,
    evidence,
    unresolvedEvidence,
    matchedTerms,
    candidateFields,
    comparison,
    insufficient: !evidence.length || unresolvedEvidence > 0 || hasUnknowns || needsBusinessCheck || candidateFields.some((item: Json) => item.evidenceMissing) || (proposal?.kind === 'relation' && proposal?.cardinality === 'unknown'),
    needsBusinessCheck,
  };
}
