type Json = Record<string, any>;

export type JoinFilter = 'source_key' | 'all' | 'unresolved';

export function fieldOptions(source: Json): string[] {
  const fields = new Set<string>();
  for (const item of source.observations ?? []) {
    if (item.write_table === source.target_table && item.kind === 'column_declaration' && item.column) {
      fields.add(item.column);
    }
  }
  return [...fields];
}

export function identityComparison(current: string[], candidate: string[]) {
  return {
    shared: current.filter(field => candidate.includes(field)),
    omitted: current.filter(field => !candidate.includes(field)),
    added: candidate.filter(field => !current.includes(field)),
  };
}

export function selectedJoins(joins: Json[], filter: JoinFilter): Json[] {
  return filter === 'all' ? joins : joins.filter(join => join.match === filter);
}

export function declaredLinksForField(declarations: Json[], field: string): Json[] {
  // The selected field belongs to the source entity. A matching target key alone is insufficient.
  return declarations.filter(link => Array.isArray(link.source_keys) && link.source_keys.includes(field));
}

export function physicalMappings(joins: Json[]) {
  const mappings = new Map<string,{endpoints: string[]; evidence: Set<string>}>();
  for (const join of joins) {
    if (join.match !== 'source_key' || join.assessment !== 'distinct_endpoints') continue;
    for (const pair of join.pairs || []) {
      const a = pair.left?.origin, b = pair.right?.origin;
      if (!pair.focus || !a?.table || !a.column || !b?.table || !b.column || a.table === b.table) continue;
      const endpoints = [a.table+'.'+a.column, b.table+'.'+b.column].sort();
      const key = JSON.stringify(endpoints);
      const entry = mappings.get(key) ?? {endpoints, evidence: new Set<string>()};
      entry.evidence.add(join.path+':'+pair.line);
      mappings.set(key,entry);
    }
  }
  return [...mappings.values()];
}

export function rightSourceLabel(join: Json): string {
  const sources: string[] = join.right_sources || [];
  const operations: string[] = join.right_operations || [];
  const has = (name: string) => sources.includes('ods_ec_saas.ods_fdm_' + name);
  const grouped = join.right_shape === 'grouped';
  if (grouped && has('order_waybill_items') && has('order_waybills')) return '订单运单汇总';
  if (grouped && has('order_item_refund_shares') && has('refunds')) return '退款份额汇总';
  if (grouped && has('fulfillment_order_items') && has('fulfillment_orders')) return '履约商品汇总';
  if (operations.includes('set_operation') && has('aftersale_cases') && has('aftersale_items')) return '售后记录分支';
  if (has('fulfillment_order_items')) return '履约商品映射来源';
  if (sources.length === 1 && has('order_items')) return '商城订单商品明细';
  return '';
}
