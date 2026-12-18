import React from 'react';
import './metric-filter-rules.css';

const sections = [
  ['metric', '本指标计入条件'],
  ['where', '来源筛选（WHERE）'],
  ['having', '分组后筛选（HAVING）'],
  ['qualify', '窗口计算后筛选（QUALIFY）'],
  ['parameter', '查询参数'],
  ['definition', '派生字段定义'],
  ['join', '关联约束（JOIN）'],
] as const;
type Rule = {
  kind: typeof sections[number][0];
  scope: string;
  expression: string;
  optional?: boolean;
};
type Analysis = {status: 'found' | 'none' | 'partial' | 'unknown'; rules: Rule[]; notes?: string[]};

function groupByScope(rules: Rule[]) {
  const groups = new Map<string, Rule[]>();
  for (const rule of rules) {
    const existing = groups.get(rule.scope);
    if (existing) existing.push(rule);
    else groups.set(rule.scope, [rule]);
  }
  return groups;
}

function legacyConditions(filters: unknown): string[] {
  if (!Array.isArray(filters)) return [];
  return filters.map(value => typeof value === 'string' ? value : value?.condition)
    .filter((value): value is string => typeof value === 'string' && !!value.trim());
}

/** Keep the original expression and its scope when presenting rules outside the mapping tab. */
export function snapshotFilterRules(analysis?: Analysis | null, legacyFilters?: unknown) {
  if (analysis == null) return legacyConditions(legacyFilters).map(expression => ({
    kind: 'where' as const, title: '来源记录的筛选条件', expression,
  }));
  const rules = Array.isArray(analysis.rules) ? analysis.rules : [];
  return sections.flatMap(([kind, title]) => rules
    .filter(rule => rule.kind === kind && rule.expression?.trim())
    .map(rule => ({
      kind, expression: rule.expression,
      title: [title, rule.scope, rule.optional ? '可选' : ''].filter(Boolean).join(' · '),
    })));
}

function parameterLabel(rule: Rule) {
  const names = Array.from(rule.expression.matchAll(/\{\{\s*([^{}]+?)\s*\}\}/g),
    match => '{{' + match[1].trim() + '}}');
  return [rule.optional ? '可选参数' : '运行时参数', ...new Set(names)].join(' ');
}

function RuleExpression({rule, longParameters}: {rule: Rule; longParameters: Rule[]}) {
  let summary = rule.expression;
  if (longParameters.includes(rule)) {
    summary = parameterLabel(rule);
  } else {
    // The server can return both the verbatim WHERE and its optional fragment.
    // Abbreviate only the exact fragment declared for this clause and scope.
    for (const param of longParameters) {
      if (param.scope === rule.scope || param.scope === rule.scope + ' · ' + rule.kind.toUpperCase()) {
        summary = summary.replaceAll(param.expression, () => '〔' + parameterLabel(param) + '〕');
      }
    }
  }
  if (summary !== rule.expression) return <details className="metric-filter-disclosure">
    <summary><code>{summary}</code></summary><code className="metric-filter-original">{rule.expression}</code>
  </details>;
  return <>
    {rule.kind === 'parameter' ? <span className="metric-filter-option">{rule.optional ? '可选参数' : '运行时参数'}</span>
      : rule.optional && <span className="metric-filter-option">可选</span>}
    <code>{rule.expression}</code>
  </>;
}

export function MetricFilterRules({analysis, legacyFilters}: {analysis?: Analysis | null; legacyFilters?: unknown}) {
  const legacy = analysis == null ? legacyConditions(legacyFilters) : [];
  const rules = Array.isArray(analysis?.rules) ? analysis.rules : [];
  const longParameters = rules.filter(rule => rule.kind === 'parameter' && rule.expression.length > 96);
  let notice = '';
  if (analysis?.status === 'none') notice = '已核对来源定义，未发现筛选条件。';
  else if (analysis?.status === 'partial') notice = '部分解析';
  else if (!legacy.length && (analysis?.status !== 'found' || !rules.length)) notice = '过滤规则待核实。';

  return <div className="metric-filter-rules" role="group" aria-label="过滤规则">
    {notice && <p className="metric-filter-notice">{notice}</p>}
    {legacy.length > 0 && <section aria-label="来源记录的筛选条件">
      <h4>来源记录的筛选条件</h4>
      <ul>{legacy.map((condition, i) => <li key={i}><code>{condition}</code></li>)}</ul>
    </section>}
    {sections.map(([kind, title]) => {
      const scopes = groupByScope(rules.filter(rule => rule.kind === kind));
      if (!scopes.size) return null;
      return <section key={kind} aria-label={title}>
        <h4>{title}</h4>
        {kind === 'parameter' && <p className="metric-filter-note">参数取值以实际运行为准。</p>}
        {Array.from(scopes, ([scope, scopedRules]) => <div className="metric-filter-scope" key={scope}>
          {scope && <p className="metric-filter-scope-name">{scope}</p>}
          <ul>{scopedRules.map((rule, i) => <li key={i}><RuleExpression rule={rule} longParameters={longParameters}/></li>)}</ul>
        </div>)}
      </section>;
    })}
    {analysis?.notes?.map((note, i) => <p className="metric-filter-note" key={i}>{note}</p>)}
  </div>;
}
