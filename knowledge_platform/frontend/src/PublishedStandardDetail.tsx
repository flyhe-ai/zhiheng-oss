import type {ReactNode} from 'react';
import {MetricFilterRules} from './MetricFilterRules';
import {isMetricProof, lineageProof} from './MetricHandoffEvidence';
import {MetricSnapshotGraph} from './MetricSnapshotGraph';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import {AuditTrail, sourceSnapshotGraph, StandardSources} from './MetricWorkbenchEvidence';
import {publishedLabels, valueText, workbenchRoot, type AuditRow, type Standard} from './MetricWorkbenchModel';
import {Facts, ReadState, RouteLink} from './MetricWorkbenchShared';

const text = (value: unknown) => typeof value === 'string' ? value.trim() : '';
const record = (value: unknown): AuditRow => value !== null && typeof value === 'object' && !Array.isArray(value)
  ? value as AuditRow : {};

/** Only use the adopted snapshot. A report's measure may be an output alias, not a physical column. */
function mappingOf(item: Standard) {
  const primary = item.sources[0] || {};
  const lineage = record(primary.lineage);
  const proof = lineageProof(primary);
  return {
    primary,
    field: text(lineage.field) || (primary.origin === 'code_metric' ? text(lineage.measure) : ''),
    output: text(lineage.measure),
    partition: text(primary.partition_column) || text(lineage.partition_column),
    branches: isMetricProof(proof) ? proof.branches : [],
  };
}

function versionedName(ref: AuditRow) {
  return valueText(ref.name || ref.id) + ' · v' + valueText(ref.version);
}

export function PublishedMapping({item}: {item: Standard}) {
  const {primary, field, output, partition, branches} = mappingOf(item);
  return <Facts items={[
    ['指标编码', <code>{item.id}</code>],
    ...(text(primary.metric_id) ? [['来源指标编码', <code>{text(primary.metric_id)}</code>]] as [string, ReactNode][] : []),
    ['适用场景', valueText(item.usage, '未登记')],
    ['计算公式', <code>{valueText(item.formula, '未登记')}</code>],
    ['来源表', item.tables?.length ? item.tables.map(table => <div key={table}><code>{table}</code></div>) : '此版本未留存'],
    ['计算字段', branches.length ? branches.map((branch,i) => <div key={i}>{branch.entity} · <code>{branch.table}</code>
      <div><code>{branch.fields.join('、')}</code></div></div>) : field ? <code>{field}</code> : '此版本未留存物理字段映射'],
    ...(!field && output ? [['来源度量', <code>{output}</code>]] as [string, ReactNode][] : []),
    ['业务时间 / 快照分区', <><code>{valueText(item.time, '此版本未留存')}</code> / <code>{partition || '此版本未留存'}</code></>],
    ['当前过滤规则', <MetricFilterRules analysis={item.filter_analysis} legacyFilters={item.filters}/>],
    ['已确认上游', item.dependencies.length ? item.dependencies.map(dep => <div key={String(dep.id)}>{versionedName(dep)}</div>) : '未登记上游指标'],
    ['语义版本摘要', item.governed_revision?.content_hash
      ? <><code>{item.governed_revision.content_hash}</code> · {item.governed_revision.semantic_id}</> : '未绑定正式指标修订'],
  ]}/>;
}

export function PublishedEvidence({item, reviewer, navigate}: {item: Standard; reviewer: boolean; navigate: (hash: string) => void}) {
  const refs = item.evidence == null ? [] : Array.isArray(item.evidence) ? item.evidence : [item.evidence];
  return <>
    <section aria-label="原始证据"><h4>原始证据 · {refs.length}</h4>
      {refs.length ? <ul className="mw-records">{refs.map((value, i) => {
        const ref = record(value);
        const source = text(ref.path) || text(ref.external_key) || text(ref.name);
        const hash = text(ref.sha256) || text(ref.block_sha256);
        return <li key={i}><details><summary>{source || text(ref.kind) || '证据 ' + (i + 1)}
          {text(ref.locator) && <> · {text(ref.locator)}</>}{hash && <> · <code>{hash.slice(0,12)}</code></>}
        </summary><pre>{valueText(value)}</pre></details></li>;
      })}</ul> : <p className="mw-muted">此版本未留存原始证据。</p>}
    </section>
    <StandardSources rows={item.sources} reviewer={reviewer} navigate={navigate}/>
    <StandardSources rows={item.views} views reviewer={reviewer} navigate={navigate}/>
  </>;
}

export function PublishedReview({item, reviewer, manageHref, navigate}: {item: Standard; reviewer: boolean; manageHref: string; navigate: (hash: string) => void}) {
  const history = useWorkbenchRead<{items: AuditRow[]}>(reviewer ? workbenchRoot + '/standards/' + encodeURIComponent(item.id) + '/history' : null, item.version);
  const events = history.data?.items.filter(row => row.standard_id === item.id &&
    typeof row.version === 'number' && row.version <= item.version);
  return <>
    <Facts items={[
      ['目录状态', publishedLabels[item.publication.status] + ' v' + item.version],
      ['业务审核', '已采纳为标准'], ['标准标识', <code>{item.id}</code>],
    ]}/>
    {reviewer ? <section className="mw-divider"><h4>截至 v{item.version} 的审核记录</h4>
      <ReadState result={history} label="审核记录"/>{events && <AuditTrail items={events}/>}
      <RouteLink href={manageHref} open={navigate}>在指标治理中查看</RouteLink>
    </section> : <section className="mw-divider"><h4>来源审核记录</h4>
      <ul className="mw-records">{[...item.sources, ...item.views].map((row, i) => {
        const at = typeof row.at === 'number' ? new Date(row.at < 1e12 ? row.at * 1000 : row.at).toLocaleString('zh-CN') : '';
        return <li key={i}><strong>{valueText(row.name || row.id)}</strong> · 来源审核 v{valueText(row.review_version)}
          <p>{[text(row.actor), at, text(row.reason)].filter(Boolean).join(' · ')}</p></li>;
      })}</ul></section>}
  </>;
}

export function PublishedGraph({item}: {item: Standard}) {
  const primary = item.sources[0];
  const focusId = item.id;
  const {nodes, edges, add, addEvidence} = sourceSnapshotGraph({
    id: focusId, label: item.name, kind: '标准指标 · v' + item.version, tone: 'metric', detail: item.definition,
  }, {detail: primary, origin: primary?.origin, tables: item.tables, formula: primary?.formula,
    time: item.time, analysis: item.filter_analysis, filters: item.filters ?? primary?.filters});

  function sourceDetail(ref: AuditRow, kind: string) {
    const version = ref.review_version ?? ref.version;
    return [kind + ' · ' + valueText(ref.name || ref.id, ''), text(ref.source_name), text(ref.id),
      version != null ? '来源审核 v' + version : '', text(ref.content_hash), text(ref.dimension), text(ref.scope)]
      .filter(Boolean).join('\n');
  }

  // Keep the adopted source and its file references together. Each linked source owns its own evidence.
  const hasPrimaryEvidence = addEvidence(item.evidence ?? primary?.evidence, '证据',
    primary ? sourceDetail(primary, '采纳来源') : '');
  function addSource(ref: AuditRow, kind: string) {
    if (!text(ref.id)) return;
    const id = 'source:' + ref.id + '/' + (ref.review_version ?? ref.version ?? '');
    add({id, label: valueText(ref.name || ref.id), kind, tone: 'candidate', detail: sourceDetail(ref, kind)}, kind);
    addEvidence(ref.evidence, '证据', '', id);
  }
  for (const ref of item.sources) {
    if (ref !== primary || !hasPrimaryEvidence) addSource(ref, ref.relation === 'link' ? '等价来源' : '采纳来源');
  }
  for (const ref of item.views) addSource(ref, '分析视图');

  function addMetricRef(ref: AuditRow, upstream: boolean) {
    if (!text(ref.id) || typeof ref.version !== 'number' || !Number.isInteger(ref.version) || ref.version < 1) return;
    const id = (upstream ? 'up:' : 'down:') + ref.id + '/' + ref.version;
    add({id, label: versionedName(ref), kind: upstream ? '上游指标' : '下游指标', tone: 'metric',
      detail: text(ref.id)}, upstream ? '计算依赖' : '被引用');
  }
  for (const dep of item.dependencies) addMetricRef(dep, true);
  for (const dep of item.downstreams || []) {
    if (dep.dependency_version === item.version) addMetricRef(dep, false);
  }
  return <MetricSnapshotGraph key={item.id + '/' + item.version} nodes={nodes} edges={edges} focusId={focusId}/>;
}
