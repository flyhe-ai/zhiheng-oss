import {useState} from 'react';
import {familyKindOrder, type MetricFamilyCard} from './MetricFamilyCards';
import {MetricShowcase, type ShowcaseDetail} from './MetricShowcase';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import {kindLabels, metricExamplesHash, publishedStandardHash, standardVersionHash, valueText, workbenchRoot,
  type Standard, type TrialHandler} from './MetricWorkbenchModel';
import {ReadState, RouteLink, TrialControl} from './MetricWorkbenchShared';
import {PublishedEvidence, PublishedGraph, PublishedMapping, PublishedReview} from './PublishedStandardDetail';

const catalogKind = (item: Standard) => Object.hasOwn(kindLabels, item.kind) ? item.kind : 'unclassified';
const normalize = (value: string) => value.normalize('NFKC').trim().toLocaleLowerCase();

function matches(item: Standard, search: string) {
  const q = normalize(search);
  return !q || [item.name, item.id, item.topic_name, item.topic_id, ...item.sources.map(row => row.metric_id)]
    .some(value => typeof value === 'string' && normalize(value).includes(q));
}

export function PublishedStandards({standardId, reviewer, navigate, onTrial}: {
  standardId: string; reviewer: boolean; navigate: (hash: string) => void; onTrial: TrialHandler;
}) {
  const result = useWorkbenchRead<{items: Standard[]}>(workbenchRoot + '/standards?published_only=true');
  const [searchAt, setSearchAt] = useState({id: standardId, text: ''});
  const search = searchAt.id === standardId ? searchAt.text : '';
  const items = (result.data?.items || []).filter(item =>
    item.publication.status === 'published' && item.publication.published_version === item.version)
    .sort((a, b) => familyKindOrder.indexOf(catalogKind(a)) - familyKindOrder.indexOf(catalogKind(b))
      || a.name.localeCompare(b.name, 'zh-CN') || a.id.localeCompare(b.id));
  const byId = new Map(items.map(item => [item.id, item]));
  const visible = items.filter(item => matches(item, search));
  const missing = !!standardId && !byId.has(standardId);
  const selected = missing ? undefined : visible.find(item => item.id === standardId) || visible[0];
  const topics = new Map<string, {id: string; label: string; count: number}>();
  for (const item of visible) {
    const previous = topics.get(item.topic_id);
    if (previous) previous.count += 1;
    else topics.set(item.topic_id, {id:item.topic_id, label:item.topic_name || item.topic_id, count:1});
  }

  function open(id: string) {
    const target = byId.get(id);
    if (!target) return;
    setSearchAt({id, text:matches(target, search) ? search : ''});
    if (id !== standardId) navigate(publishedStandardHash(id));
  }
  function changeSearch(next: string) {
    const found = items.filter(item => matches(item, next));
    const move = standardId && found.length && !found.some(item => item.id === standardId)
      ? found.find(item => item.topic_id === selected?.topic_id) || found[0] : undefined;
    setSearchAt({id:move?.id || standardId, text:next});
    if (move) navigate(publishedStandardHash(move.id));
  }
  const cards: MetricFamilyCard[] = visible.filter(item => selected && item.topic_id === selected.topic_id).map(item => ({
    id:item.id, label:item.name, kind:catalogKind(item),
    grain:item.grain, unit:item.unit, formula:item.formula || '', edition:'v' + item.version,
    upstreams:item.dependencies.map(ref => {
      const id = String(ref.id);
      return {id, label:valueText(ref.name || id) + ' · v' + valueText(ref.version),
        canOpen:typeof ref.version === 'number' && byId.get(id)?.version === ref.version};
    }),
  }));
  function trial(id: string, label?: string) {
    const item = byId.get(id);
    return item && <TrialControl owner={item} trial={item.trial} onTrial={onTrial} label={label}/>;
  }
  let detail: ShowcaseDetail | undefined;
  if (selected) {
    const item = selected;
    const grain = item.grain === 'day' ? '按日' : item.grain === 'hour' ? '按小时' : item.grain;
    detail = {
      key:item.id + '/' + item.version, title:item.name,
      meta:[item.topic_name || item.topic_id, kindLabels[item.kind] || kindLabels.unclassified, grain, item.unit].filter(Boolean).join(' · '),
      badge:'已上架 v' + item.version, definition:valueText(item.definition),
      trial:trial(item.id, '预览与试算'), mapping:<PublishedMapping item={item}/>,
      evidence:<PublishedEvidence item={item} reviewer={reviewer} navigate={navigate}/>,
      review:<PublishedReview item={item} reviewer={reviewer} manageHref={standardVersionHash(item.id)} navigate={navigate}/>,
      graph:<PublishedGraph item={item}/>,
    };
  }
  let state;
  if (!result.data) state = <ReadState result={result} label="已上架标准"/>;
  else if (missing) state = <div className="mw-state" role="status">该指标已下架或当前不可见。
    <RouteLink href={publishedStandardHash()} open={navigate}>查看全部已上架指标</RouteLink></div>;
  else if (!selected) state = <p className="mw-empty" role="status">{items.length ? '没有匹配的指标，可更换名称或编码。' : '暂无可见的已上架指标。'}</p>;
  return <MetricShowcase title="标准展示" summary={result.data ? items.length + ' 个已上架指标 · 按业务主题查看' : undefined}
    actions={<><RouteLink href={metricExamplesHash('', selected?.id)} open={navigate}>标准化示例</RouteLink>
      <button type="button" onClick={result.retry}>刷新展示</button></>}
    searchLabel="查找指标或编码" search={search} onSearch={changeSearch} topics={missing ? [] : [...topics.values()]}
    topicId={selected?.topic_id || ''} onTopic={id => {const first = visible.find(item => item.topic_id === id); if (first) open(first.id);}}
    familyLabel={selected?.topic_name || selected?.topic_id || '已上架指标'} cards={cards}
    selectedId={selected?.id || ''} onSelect={open} onOpen={open} trialFor={id => trial(id)} detail={detail} state={state}/>;
}
