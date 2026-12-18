import {useState, type ComponentProps, type ReactNode} from 'react';
import {ArrowLeftOutlined} from '@ant-design/icons';
import {catalogFamilyNodes, type MetricFamily, type MetricFamilyNode} from './metricCatalogView';
import {familyKindOrder, type MetricFamilyCard} from './MetricFamilyCards';
import {MetricFilterRules} from './MetricFilterRules';
import {MetricShowcase, type ShowcaseDetail} from './MetricShowcase';
import {CatalogDependencyGraph, type CatalogGraphData} from './MetricSnapshotGraph';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import {kindLabels, publishedStandardHash, valueText} from './MetricWorkbenchModel';
import {Facts, ReadState} from './MetricWorkbenchShared';

type ExampleNode = MetricFamilyNode & {content_hash?: string};
type ExampleMetric = {
  id: string; label: string; content_hash: string; can_trial: boolean;
  table: string; measure: string; event_time: string; partition_column: string;
  filters?: unknown; filter_analysis?: ComponentProps<typeof MetricFilterRules>['analysis'];
  base_metric_id?: string; base_content_hash?: string; dependency_hashes?: Record<string, string>;
  evidence?: {path: string; locator: string; sha256?: string}[]; source_sql?: string;
};
type ExampleCatalog = {items: ExampleMetric[]; metric_family?: MetricFamily};
type ExampleGraphData = CatalogGraphData & {content_hash: string};

function ExampleGraph({item, reloadCatalog}: {item: ExampleMetric; reloadCatalog: () => void}) {
  const result = useWorkbenchRead<ExampleGraphData>('/api/ecommerce/graph/' + encodeURIComponent(item.id));
  const graph = result.data;
  if (!graph) return <ReadState label="示例依赖图" result={result}/>;
  const nodeIds = new Set(Array.isArray(graph.nodes) ? graph.nodes.map(node => node.id) : []);
  if (graph.content_hash !== item.content_hash || !Array.isArray(graph.nodes)
    || !graph.nodes.some(node => node.id === item.id && node.kind === 'metric') || !Array.isArray(graph.edges)
    || graph.edges.some(edge => !nodeIds.has(edge.source) || !nodeIds.has(edge.target))) {
    return <div className="mw-state" role="alert">依赖图与所选指标或定义版本不一致。
      <button type="button" onClick={reloadCatalog}>重新读取示例</button></div>;
  }
  return <CatalogDependencyGraph key={item.id + '/' + item.content_hash} data={graph}
    focusId={item.id} eventTime={item.event_time}/>;
}

function ExampleEvidence({item, node}: {item: ExampleMetric; node: ExampleNode}) {
  const refs = item.evidence || [];
  return <>
    <h4>示例模板</h4>
    <ul className="ms-example-evidence"><li><code>{node.kind === 'atomic'
      ? 'backend/kgsp/ecommerce.py · Ecommerce._metric_sql' : 'backend/kgsp/gmv_family.py · compile_family_sql'}</code>
      <span>{node.id}</span></li></ul>
    <h4>{node.kind === 'atomic' ? '来源定义' : '基础 GMV 来源定义'}</h4>
    {refs.length > 0 && <ul className="ms-example-evidence">{refs.map((ref, index) =>
      <li key={index}><code>{ref.path}</code><span>{ref.locator}</span>
        {ref.sha256 && <small title={ref.sha256}>SHA-256 <code>{ref.sha256.slice(0, 12)}</code></small>}</li>)}</ul>}
    {!refs.length && <p className="ms-example-note">当前定义未提供来源证据。</p>}
    {item.source_sql && <p className="ms-example-note">来源 SQL · <code>{item.source_sql}</code></p>}
  </>;
}

function ExampleMapping({node, item, upstreams, onOpen}: {
  node: ExampleNode; item: ExampleMetric; upstreams: MetricFamilyCard['upstreams']; onOpen: (id: string) => void;
}) {
  const version = (hash: string) => <code title={hash}>{hash.slice(0, 16)}</code>;
  return <Facts items={[
    ['示例编码', <code>{item.id}</code>],
    ['计算公式', <code>{node.formula}</code>],
    ['来源表', <code>{item.table}</code>], ['计算字段', <code>{item.measure}</code>],
    ['业务时间 / 快照', <><code>{item.event_time}</code> / <code>{item.partition_column}</code></>],
    ['业务窗口', node.window === 'single_day' ? '单个业务日' : '所选业务日期区间，最多 31 天'],
    ['当前过滤规则', <MetricFilterRules analysis={item.filter_analysis} legacyFilters={item.filters}/>],
    ['示例上游', upstreams.length ? upstreams.map(ref => <div key={ref.id}>
      {ref.canOpen ? <button type="button" className="ms-upstream" aria-label={'查看上游' + ref.label}
        onClick={() => onOpen(ref.id)}>{ref.label}</button> : ref.label}
      {item.dependency_hashes?.[ref.id] && <> · {version(item.dependency_hashes[ref.id])}</>}
    </div>) : '无上游指标'],
    ...(item.base_metric_id ? [['基础口径', <><code>{item.base_metric_id}</code>
      {item.base_content_hash && <> · {version(item.base_content_hash)}</>}</>]] as [string, ReactNode][] : []),
    ['示例定义摘要', version(item.content_hash)],
  ]}/>;
}

const normalize = (text: string) => text.normalize('NFKC').trim().toLocaleLowerCase();
function matchesVersion(node: ExampleNode, item?: ExampleMetric) {
  return !!item?.content_hash && (!node.content_hash || node.content_hash === item.content_hash);
}

export function MetricExampleShowcase({initialMetricId, onTrial, onReturnToPublished}: {
  initialMetricId: string; onTrial: (id: string) => void; onReturnToPublished?: () => void;
}) {
  const catalog = useWorkbenchRead<ExampleCatalog>('/api/ecommerce/catalog?include_family=true');
  const [query, setQuery] = useState('');
  const [requestedId, setRequestedId] = useState(initialMetricId);
  const family = catalog.data?.metric_family;
  const items = catalog.data?.items || [];
  const nodes: ExampleNode[] = catalogFamilyNodes(items, family);
  const itemById = new Map(items.map(item => [item.id, item]));
  const nodeById = new Map(nodes.map(node => [node.id, node]));
  const familyLabel = family?.label || '';
  function matching(text: string) {
    const q = normalize(text);
    if (!q || normalize(familyLabel).includes(q)) return nodes;
    return nodes.filter(node => [node.id, node.label].some(value => normalize(value).includes(q)));
  }
  function search(text: string) {
    setQuery(text);
    const matches = matching(text);
    if (matches.length && !matches.some(node => node.id === requestedId)) setRequestedId(matches[0].id);
  }
  function open(id: string) { setQuery(''); setRequestedId(id); }
  function trial(id: string, detail = false) {
    const node = nodeById.get(id);
    const item = itemById.get(id);
    if (!node) return null;
    const ready = node.can_trial && item?.can_trial && matchesVersion(node, item);
    const reason = ready ? undefined : '当前示例版本暂不可试算。';
    const control = <button type="button" className="ms-trial" disabled={!ready} title={reason} aria-description={reason}
      aria-label={detail ? '预览与试算' : '试算' + node.label} onClick={() => onTrial(id)}>{detail ? '预览与试算' : '试算'}</button>;
    return !ready && detail ? <div className="mw-inline mw-trial">{control}<span className="mw-muted">{reason}</span></div> : control;
  }
  const visible = matching(query);
  const cards: MetricFamilyCard[] = visible.map(node => {
    const item = itemById.get(node.id);
    return {...node, upstreams: node.depends_on.map(id => {
      const upstream = nodeById.get(id);
      const expected = item?.dependency_hashes?.[id];
      const source = itemById.get(id);
      return {id, label: upstream?.label || id, canOpen: !!upstream && !!expected
        && expected === source?.content_hash && matchesVersion(upstream, source)};
    })};
  });
  const node = visible.find(entry => entry.id === requestedId);
  const item = node && itemById.get(node.id);
  const card = cards.find(entry => entry.id === requestedId);
  const counts = familyKindOrder.map(kind => {
    const count = nodes.filter(entry => entry.kind === kind).length;
    return count ? count + ' 个' + kindLabels[kind] : '';
  }).filter(Boolean);
  let detail: ShowcaseDetail | undefined;
  if (node && item && card && matchesVersion(node, item)) {
    detail = {
      key: item.id + '/' + item.content_hash, title: node.label, badge: '固定示例',
      meta: [familyLabel + ' / ' + kindLabels[node.kind], node.grain === 'hour' ? '按小时' : '按日', node.unit].join(' · '),
      definition: node.description, trial: trial(node.id, true),
      mapping: <ExampleMapping node={node} item={item} upstreams={card.upstreams} onOpen={open}/>,
      evidence: <ExampleEvidence node={node} item={item}/>,
      review: <><h4>固定演示样例</h4><p className="ms-example-note">示例用于查看指标定义与试算。此处没有真实的审核人、上架版本或发布记录。</p></>,
      graph: <ExampleGraph item={item} reloadCatalog={catalog.retry}/>,
    };
  }
  let state: ReactNode;
  if (catalog.loading || catalog.error) state = <ReadState label="标准化示例" result={catalog}/>;
  else if (node && !detail) state = <div role="alert" className="mw-state">示例定义版本已变化。
    <button type="button" onClick={catalog.retry}>重新读取示例</button></div>;
  else if (!visible.length) state = <p className="ms-empty" role="status">{query.trim()
    ? '没有匹配的示例，请更换名称或编码。' : '当前目录没有可展示的标准化示例。'}</p>;
  else if (!node) state = <p className="ms-empty" role="status">链接中的示例当前不可见，请选择下方的指标。</p>;
  return <MetricShowcase title="标准化示例" summary={counts.length ? familyLabel + '示例 · ' + counts.join('、') : undefined}
    actions={<button type="button" onClick={onReturnToPublished || (() => {window.location.hash = publishedStandardHash();})}>
      <ArrowLeftOutlined aria-hidden="true"/>返回标准展示</button>}
    search={query} onSearch={search} searchLabel="查找示例"
    topics={family && visible.length ? [{id: family.id, label: family.label, count: visible.length}] : []}
    topicId={family?.id || ''} onTopic={() => {if (visible[0]) setRequestedId(visible[0].id);}}
    familyLabel={familyLabel} cards={cards} selectedId={node?.id || ''} onSelect={setRequestedId}
    onOpen={open} trialFor={trial} detail={detail} state={state}/>;
}
