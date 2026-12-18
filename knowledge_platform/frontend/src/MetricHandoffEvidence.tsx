import './metric-handoff-evidence.css';

type Branch = {table: string; entity: string; fields: string[]; filters: string[]; deduplication: string};
const ruleStates = {pending: '待审核', approved: '已审核', rejected: '已退回'} as const;
type Rule = {name: string; description: string; state?: keyof typeof ruleStates};
export type MetricProof = {
  revision_id: string; sql: string; sql_sha256: string; measure: string; formula: string; combination: string;
  branches: Branch[]; rules: Rule[];
};
export type MetricHandoff = {
  status: 'ready' | 'linked' | 'unavailable'; reason?: string;
  topic_id?: string; topic_name?: string; item_id?: string; proof?: MetricProof;
};

const record = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;
const filled = (value: unknown): value is string => typeof value === 'string' && !!value.trim();
const strings = (value: unknown): value is string[] => Array.isArray(value) && value.every(filled);

export function isMetricProof(value: unknown): value is MetricProof {
  if (!record(value)) return false;
  return [value.revision_id, value.sql, value.sql_sha256, value.measure, value.formula, value.combination].every(filled)
    && Array.isArray(value.branches) && value.branches.length > 0
    && value.branches.every(branch => record(branch) && filled(branch.table) && filled(branch.entity)
      && strings(branch.fields) && branch.fields.length > 0 && strings(branch.filters) && filled(branch.deduplication))
    && Array.isArray(value.rules) && value.rules.every(rule => record(rule) && filled(rule.name) && typeof rule.description === 'string');
}

export function lineageProof(detail: unknown) {
  return record(detail) && record(detail.lineage) ? detail.lineage.ontology_handoff : undefined;
}

export function MetricHandoffEvidence({proof}: {proof: MetricProof}) {
  return <section className="metric-handoff-proof" aria-label="指标计算依据">
    <h3>指标计算依据</h3>
    <dl>
      <dt>选中度量</dt><dd><code>{proof.measure}</code></dd>
      <dt>计算公式</dt><dd><code>{proof.formula}</code></dd>
      <dt>分支合计</dt><dd><code>{proof.combination}</code></dd>
    </dl>
    {proof.branches.map((branch, index) => <section key={index} className="metric-handoff-branch">
      <h4>{branch.entity} · <code>{branch.table}</code></h4>
      <dl>
        <dt>来源字段</dt><dd><code>{branch.fields.join('、')}</code></dd>
        <dt>过滤条件</dt><dd>{branch.filters.length ? <ul>{branch.filters.map((filter, i) =>
          <li key={i}><code>{filter}</code></li>)}</ul> : '无'}</dd>
        <dt>去重口径</dt><dd><code>{branch.deduplication}</code></dd>
      </dl>
    </section>)}
    <details><summary>查看完整 SQL 与摘要</summary>
      <dl><dt>来源修订</dt><dd><code>{proof.revision_id}</code></dd>
        <dt>SQL SHA-256</dt><dd><code>{proof.sql_sha256}</code></dd></dl>
      <pre><code>{proof.sql}</code></pre>
    </details>
    {proof.rules.length > 0 && <details><summary>抽取的文档口径（独立审核） · {proof.rules.length}</summary>
      <dl>{proof.rules.map((rule, i) => <div key={i}><dt>{rule.name} · {
        rule.state && Object.hasOwn(ruleStates, rule.state) ? ruleStates[rule.state] : '未记录审核状态'
      }</dt><dd>{rule.description}</dd></div>)}</dl>
    </details>}
  </section>;
}
