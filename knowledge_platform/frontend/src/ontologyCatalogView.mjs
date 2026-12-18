const ANALYSIS_KINDS = new Set(['metric', 'dimension']);

export function ontologyCatalogItems(items = []) {
  return items.filter(item => !ANALYSIS_KINDS.has(item.asset_type));
}

export function analysisCatalogItems(items = []) {
  return items.filter(item => ANALYSIS_KINDS.has(item.asset_type));
}

// The reference model and the release index share a card only on an exact object ID.
// Labels, SQL table names and the free-text notes used when creating a draft are not keys.
export function unifiedOntologyCatalog(reference = [], published = [], referenceHash) {
  const refs = ontologyCatalogItems(reference);
  const refsById = new Map(refs.map(item => [item.id, item]));
  const claimed = new Set();
  const bindings = new Map();
  for (const row of published) {
    if (row.kind==='entity' && row.reference_asset_id) {
      bindings.set(row.reference_asset_id,(bindings.get(row.reference_asset_id)||0)+1);
    }
  }
  const liveIds = new Set(published.map(row=>row.semantic_id));
  const liveCards = published.map(live => {
    const bound = refsById.get(live.reference_asset_id);
    const ref = refsById.get(live.semantic_id) ||
      (live.kind==='entity' && bound?.asset_type==='entity' && bindings.get(bound.id)===1 && !liveIds.has(bound.id) &&
       referenceHash && live.reference_model_hash===referenceHash ? bound : undefined);
    if (ref) claimed.add(ref.id);
    return {
      id: live.semantic_id, label: live.name, asset_type: live.kind === 'rule' ? 'concept' : live.kind,
      live, domain: ref?.domain, reference: ref,
    };
  });
  return [...liveCards, ...refs.filter(item => !claimed.has(item.id))
    .map(reference => ({id:reference.id, label:reference.label, asset_type:reference.asset_type,
      domain:reference.domain, reference}))];
}

export function catalogCardMatches(card, search, kind, domain) {
  if ((kind !== 'all' && card.asset_type !== kind) || (domain !== 'all' && (card.domain || 'unspecified') !== domain)) return false;
  const ref = card.reference;
  const terms = [card.id, card.label, card.live?.revision_id, ref?.id, ref?.label, ref?.physical?.table,
    ...(ref?.definition?.aliases || []), ...(card.live?.search_terms || [])];
  return terms.filter(value => typeof value === 'string').some(value => value.toLowerCase().includes(search.trim().toLowerCase()));
}
