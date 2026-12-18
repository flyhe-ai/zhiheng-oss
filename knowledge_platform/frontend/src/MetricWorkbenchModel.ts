export const workbenchRoot = '/api/semantic/v1/metric-workbench';
export const pageSize = 25;

export type TrialBinding = {
  id: string;
  content_hash: string;
  standard_id?: string;
  standard_version?: number;
};
export type Trial = {metric_id: string | null; reason: string; binding: TrialBinding | null};
export type TrialHandler = (metricId: string, binding?: TrialBinding) => void;
export type Filters = {q: string; status: string; source_id: string};
export const emptyFilters: Filters = {q: '', status: '', source_id: ''};
export type TopicRef = {id: string; name: string; revision?: string};
export type Topic = TopicRef & {aliases: string[]; count: number; pending: number};
export type Page<T> = {items: T[]; total: number; page: number; page_size: number};
export type Topics = Page<Topic> & {
  coverage: {total: number; grouped: number; unassigned: number; unidentified: number; archived: number};
};
export type AuditRow = Record<string, unknown>;
export type FilterAnalysis = {
  status: 'found' | 'none' | 'partial' | 'unknown';
  rules: {kind: 'metric' | 'where' | 'having' | 'qualify' | 'parameter' | 'definition' | 'join';
    scope: string; expression: string; optional?: boolean}[];
  notes?: string[];
};
export type Candidate = {
  id: string; name: string; topic_id: string; topic_name: string; topic_reason?: string | null;
  content_hash: string; review_version: number;
  origin: string; source_id: string | null; source_name: string; source_state: string; review_status: string;
  formula: string; filter_summary: string; grain: string; unit: string; time: string; tables: string[];
  intake_active?: boolean; measure?: string; source_revision?: string;
  trial: Trial; publication: {status: string; version?: number; content_hash?: string | null} | null;
};
export type CandidateDetail = Candidate & {
  definition?: unknown; detail?: unknown; evidence: unknown; history?: AuditRow[];
  filter_analysis?: FilterAnalysis | null;
};
export type Candidates = Page<Candidate> & {topic: TopicRef};
export const kindLabels = {
  unclassified: '暂未分类', atomic: '原子指标', derived: '派生指标', composite: '复合指标',
};
export type Kind = keyof typeof kindLabels;
export type Standard = {
  id: string; name: string; topic_id: string; topic_name?: string; kind: Kind; usage: string;
  definition: string; unit: string; grain: string; version: number; publication: {
    status: 'draft' | 'published' | 'withdrawn'; version?: number; published_version?: number | null; history?: AuditRow[];
  };
  formula?: string; sources: AuditRow[]; views: AuditRow[]; dependencies: AuditRow[]; trial: Trial;
  pending_relations?: AuditRow[]; filters?: unknown; filter_analysis?: FilterAnalysis | null; tables?: string[];
  time?: string; evidence?: unknown; downstreams?: AuditRow[];
  governed_revision?: {id: string; semantic_id: string; content_hash: string} | null;
};

export const decisionLabels = {
  adopt: '采纳为独立指标', link: '关联已有指标', view: '确认为分析视图',
  hold: '待补证', conflict: '标记口径冲突', exclude: '排除候选', move: '调整主题',
};
export type Decision = keyof typeof decisionLabels;
export type DecisionReceipt = {
  id: string; action: Decision; content_hash: string; review_version: number;
  standard_id: string | null; standard_version: number | null;
};
export const reviewLabels: Record<string, string> = {
  pending: '待确认', adopted: '已采纳', linked: '已关联', view: '已确认为分析视图',
  hold: '待补证', conflict: '口径冲突', excluded: '已排除',
};
const sourceLabels: Record<string, string> = {
  code_metric: '代码定义', metabase_card: 'Metabase 报表', pending_review: '来源待审核',
  confirmed: '来源已确认', new_candidate: '来源已登记', catalog_published: '来源已上架',
  catalog_withdrawn: '来源已下架', conflict: '来源口径冲突', requires_modeling: '来源需建模',
  rejected: '来源已退回', never: '来源未上架', published: '来源已上架', withdrawn: '来源已下架',
};
export const sourceLabel = (value: string) => sourceLabels[value] || value;
export const sourceCaption = (item: Candidate) =>
  [...new Set([item.source_name, sourceLabel(item.origin)].filter(Boolean))].join(' · ');
export const reviewLabel = (value: string) => reviewLabels[value] || value;
export const publishedLabels = {draft: '已确认 · 待上架', published: '已上架', withdrawn: '已下架'};
export const specialTopics = {unassigned: '待归组', unidentified: '待识别', archived: '已归档'};

export function parseWorkbenchHash(hash: string) {
  const [section, search] = hash.split('?');
  const params = new URLSearchParams(search);
  const governance = section === '#metric-governance' || section === '#workbench';
  const legacyStandards = section === '#governed-metrics';
  const view = params.get('view');
  const id = params.get('standard_id') || '';
  const published = (legacyStandards || governance) && view === 'published' ? {id} : null;
  const versions = !published && (legacyStandards || (governance && view === 'versions'));
  const sources = governance && !published && !versions;
  return {standards: legacyStandards || versions, published,
    ...(versions ? {standardId: id} : {}),
    ...(section === '#metric-sources' ? {legacySources: true} : {}),
    topic: sources ? params.get('topic') || '' : '', candidate: sources ? params.get('candidate') || '' : ''};
}

export function standardVersionHash(id = '') {
  const params = new URLSearchParams({view: 'versions'});
  if (id) params.set('standard_id', id);
  return '#metric-governance?' + params;
}

export function metricExamplesHash(metricId = '', fromStandard = '') {
  const params = new URLSearchParams();
  if (metricId) params.set('metric_id', metricId);
  if (fromStandard) params.set('from_standard', fromStandard);
  return '#metric-examples' + (params.size ? '?' + params : '');
}

export function publishedStandardHash(id = '') {
  const params = new URLSearchParams({view: 'published'});
  if (id) params.set('standard_id', id);
  return '#governed-metrics?' + params;
}

export function governanceHash(topic = '', candidate = '') {
  const params = new URLSearchParams();
  if (topic) params.set('topic', topic);
  if (candidate) params.set('candidate', candidate);
  return '#metric-governance' + (params.size ? '?' + params : '');
}

export function listPath(topic: string, filters: Filters, page: number) {
  const path = topic ? '/topics/' + encodeURIComponent(topic) + '/candidates' : '/topics';
  const params = new URLSearchParams({q: filters.q.trim(), status: filters.status,
    source_id: filters.source_id.trim(), page: String(page), page_size: String(pageSize)});
  return workbenchRoot + path + '?' + params;
}
export const candidatePath = (id: string) => workbenchRoot + '/candidates/' + encodeURIComponent(id);
export const publicationPath = (id: string) => workbenchRoot + '/standards/' + encodeURIComponent(id) + '/publication';
export const canReview = (role: string) => role === 'reviewer' || role === 'admin';

export function valueText(value: unknown, missing = '未提供'): string {
  if (value == null || value === '' || (Array.isArray(value) && !value.length)) return missing;
  if (typeof value === 'string') return value.trim() || missing;
  if (Array.isArray(value) && value.every(item => typeof item === 'string')) return value.join('、');
  return typeof value === 'object' ? JSON.stringify(value, null, 2) : String(value);
}

export type TrialOwner = {id: string; content_hash: string} | {id: string; version: number};
export function checkTrial(trial: Trial | undefined, owner: TrialOwner) {
  const binding = trial?.binding;
  if (!trial?.metric_id || !binding?.id || !binding.content_hash) {
    return {ready: false as const, reason: trial?.reason || '尚未取得本版本的受控试算映射。'};
  }
  const matches = 'version' in owner
    ? Number.isInteger(owner.version) && binding.standard_id === owner.id && binding.standard_version === owner.version
    : binding.id === owner.id && binding.content_hash === owner.content_hash;
  if (!matches) return {ready: false as const, reason: '试算绑定与当前版本不一致，请重新读取。'};
  return {ready: true as const, metricId: trial.metric_id, binding};
}

export type RevisionRef = {id: string; version: number};
export type DecisionDraft = {
  action: Decision | ''; reason: string; name: string; usage: string; definition: string;
  unit: string; grain: string; kind: Kind; formula: string; dependencies: RevisionRef[];
  target: RevisionRef | null; dimension: string; topic_id: string; topic_name: string;
};

export function initialDraft(item: CandidateDetail): DecisionDraft {
  return {action: '', reason: '', name: item.name, usage: '',
    definition: typeof item.definition === 'string' ? item.definition : '',
    unit: item.unit || '', grain: item.grain || '', kind: 'unclassified', formula: item.formula || '',
    dependencies: [], target: null, dimension: '', topic_id: '', topic_name: ''};
}

export function decisionBody(item: CandidateDetail, draft: DecisionDraft): Record<string, unknown> {
  const {action, target, kind} = draft;
  if (!item.content_hash || !Number.isInteger(item.review_version)) throw new Error('缺少来源版本，请重新读取。');
  if (!action || !draft.reason.trim()) throw new Error('请选处理方式并填写审核理由。');
  const body = {action, reason: draft.reason.trim(), expected_hash: item.content_hash, expected_version: item.review_version};
  if (action === 'adopt') {
    const fields = {name: draft.name.trim(), usage: draft.usage.trim(), definition: draft.definition.trim(),
      unit: draft.unit.trim(), grain: draft.grain.trim()};
    if (Object.values(fields).some(value => !value)) throw new Error('请补全指标名称、适用场景、定义、单位和粒度。');
    const needsParents = kind === 'derived' || kind === 'composite';
    if (needsParents && (!draft.formula.trim() || !draft.dependencies.length)) throw new Error('请选择已确认的上游版本，并填写计算公式。');
    return {...body, ...fields, kind, formula: draft.formula.trim(), dependencies: needsParents ? draft.dependencies : [],
      ...(target ? {target_id: target.id, target_version: target.version} : {})};
  }
  if (action === 'link' || action === 'view') {
    if (!target?.id || !Number.isInteger(target.version)) throw new Error('请选择目标指标及版本。');
    if (action === 'view' && !draft.dimension.trim()) throw new Error('请填写分析维度或时间窗口。');
    return {...body, target_id: target.id, target_version: target.version, usage: draft.usage.trim(),
      ...(action === 'view' ? {dimension: draft.dimension.trim()} : {})};
  }
  if (action === 'move') {
    if (draft.topic_name.trim()) return {...body, topic_name: draft.topic_name.trim()};
    if (!draft.topic_id || draft.topic_id === item.topic_id) throw new Error('请选择另一个主题或填写新主题名称。');
    return {...body, topic_id: draft.topic_id};
  }
  return body;
}
