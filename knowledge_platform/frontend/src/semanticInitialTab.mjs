export function semanticInitialTab(hash) {
  if (['#metric-sources','#metric-governance'].includes(hash.split('?')[0])) return 'metric-governance';
  if (hash === '#ontology-releases') return 'releases';
  if (hash === '#sources') return 'sources';
  return 'governance';
}
