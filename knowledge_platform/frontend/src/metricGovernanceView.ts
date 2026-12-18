export type CatalogAction = 'publish' | 'withdraw';
export type PublicationControl = {action: CatalogAction; button: string; reasonLabel: string; initialReason: string};
type Publication = {
  status: 'never' | 'published' | 'withdrawn';
  version: number;
  history: {version: number; action: CatalogAction; actor: string; reason: string; at: number}[];
};

type GovernanceRow = {
  stable_key?: string;
  metric_id?: string | null;
  name?: string;
  origin?: string;
  state?: string;
  intake_active?: boolean;
  content_hash?: string;
  review_reason?: string | null;
  publication?: Publication;
  lineage?: {
    status?: string;
    tables?: string[];
    execution_scope?: string;
    requires_dwd_dws_modeling?: boolean;
    excluded_source?: boolean;
  };
};

export function governanceTrialMetric(row: GovernanceRow) {
  if (row.stable_key === 'code:ec_gmv' && row.origin === 'code_metric' && row.metric_id === 'ec_gmv'
      && row.lineage?.execution_scope === 'existing_trial' && !row.lineage.excluded_source) return 'ec_gmv';
}

export function priorCatalogStatus(row: GovernanceRow) {
  if (row.publication?.status === 'published' && row.state !== 'catalog_published') return '旧版已上架';
  if (row.publication?.status === 'withdrawn' && row.state !== 'catalog_withdrawn') return '目录已下架';
}

export function publicationView(row: GovernanceRow) {
  const p = row.publication;
  if (!p || !['never', 'published', 'withdrawn'].includes(p.status) || !Array.isArray(p.history)
      || !Number.isSafeInteger(p.version) || (p.status === 'never' ? p.version !== 0 : p.version < 1)) return null;

  const prior = priorCatalogStatus(row);
  const labels = {never: '从未上架', published: '已上架', withdrawn: '已下架'};
  const controls: PublicationControl[] = [];
  if (row.intake_active !== false && (row.state === 'new_candidate' || (p.status === 'withdrawn' && row.state === 'catalog_withdrawn'))) {
    const verb = {never: '上架', published: '新版本上架', withdrawn: '重新上架'}[p.status];
    controls.push({action: 'publish', reasonLabel: verb + '理由',
      button: p.status === 'published' ? '上架新版本并替换旧版' : verb + '到指标目录',
      initialReason: p.status === 'never' ? row.review_reason || '' : ''});
  }
  if (p.status === 'published') {
    controls.push({action: 'withdraw', button: '从指标目录下架', reasonLabel: '下架理由', initialReason: ''});
  }

  let note = '';
  if (p.status === 'published' && row.state === 'pending_review') note = '新来源待审核，目录仍展示此前上架的版本。下架后，新来源继续待审核。';
  else if (p.status === 'published' && row.state === 'new_candidate') note = '当前来源已审核，可直接替换目录中的旧版，也可单独撤下旧版。';
  else if (p.status === 'withdrawn' && row.state === 'pending_review') note = '重新上架前，请先审核当前来源并登记为新指标候选。';

  return {...p, label: prior || labels[p.status], note, controls};
}

export function publicationRequest(row: GovernanceRow, action: CatalogAction, reason: string) {
  const view = publicationView(row);
  const trimmed = reason.trim();
  if (!view?.controls.some(control => control.action === action) || !row.content_hash || !trimmed || trimmed.length > 2000) return null;
  return {expected_hash: row.content_hash, expected_version: view.version, reason: trimmed};
}

const identifiers: Record<string, string[]> = {
  gmv: ['ec_gmv'],
  valid_orders: ['ec_valid_order_cnt'],
  refund: ['ec_after_sales_refund_amt', 'ec_refund_amount'],
};

export const firstBatchLabels: Record<string, string> = {
  gmv: '电商 GMV',
  valid_orders: '有效订单量',
  refund: '退款金额',
};

export function firstBatchGroup(row: GovernanceRow): string | undefined {
  const metricId = String(row.metric_id || '').toLowerCase();
  const name = String(row.name || '').toLowerCase();

  if (identifiers.gmv.includes(metricId) || (/gmv|商品成交额|商品成交金额/.test(name) && !/广告|投放|归因/.test(name))) {
    return 'gmv';
  }
  if (identifiers.valid_orders.includes(metricId) || /有效.{0,8}订单|订单.{0,8}有效/.test(name)) {
    return 'valid_orders';
  }
  if (identifiers.refund.includes(metricId) || /退款金额|退款总额/.test(name)) {
    return 'refund';
  }
  return undefined;
}

export function lineageIssue(row: GovernanceRow): string | undefined {
  const lineage = row.lineage || {};
  if (lineage.excluded_source) return '引用了已排除的订单表';
  if (lineage.status === 'metadata_access_denied') return 'Metabase 无权读取上游，底表待核实';
  if (lineage.status === 'no_physical_tables') return '尚未从查询中定位到物理表';
  if (lineage.requires_dwd_dws_modeling) return '直接读取 ODS，需评估 DWD/DWS 加工';
  if (row.origin === 'metabase_card' && !lineage.tables?.length) return '来源表待核实';
  return undefined;
}

export function matchesGovernanceScope(row: GovernanceRow, scope: string): boolean {
  switch(scope){
    case 'first_batch': return !!firstBatchGroup(row);
    case 'pending': return row.state === 'pending_review';
    case 'new_candidate': return row.state === 'new_candidate';
    case 'requires_modeling': return row.state === 'requires_modeling';
    case 'conflict': return row.state === 'conflict';
    case 'lineage': return !!lineageIssue(row);
    case 'attention': return row.state === 'requires_modeling' || row.state === 'conflict' || !!lineageIssue(row);
    default: return scope === 'all';
  }
}

export function summarizeGovernance(rows: GovernanceRow[]) {
  const firstBatch = {gmv: 0, valid_orders: 0, refund: 0};
  for (const row of rows) {
    const group = firstBatchGroup(row);
    if (group && group in firstBatch) firstBatch[group as keyof typeof firstBatch] += 1;
  }
  return {
    firstBatch,
    pending: rows.filter(row => row.state === 'pending_review').length,
    conflicts: rows.filter(row => row.state === 'conflict').length,
    lineageGaps: rows.filter(row => !!lineageIssue(row)).length,
  };
}
