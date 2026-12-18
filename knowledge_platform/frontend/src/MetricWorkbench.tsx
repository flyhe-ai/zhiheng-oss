import React, {useCallback, useEffect, useRef, useState} from 'react';
import {canReview, emptyFilters, governanceHash, listPath, parseWorkbenchHash, publishedStandardHash, reviewLabels,
  sourceCaption, specialTopics, standardVersionHash, valueText} from './MetricWorkbenchModel';
import type {Candidate, Candidates, Filters, Topics, TrialHandler} from './MetricWorkbenchModel';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import {CandidatePage, Comparison} from './MetricWorkbenchEvidence';
import {TopicChangeForm} from './MetricWorkbenchDecision';
import {LegacyDirectory, Standards} from './MetricWorkbenchStandards';
import {PublishedStandards} from './PublishedStandards';
import {Pager, ReadState, RouteLink, SourceStates, TrialControl} from './MetricWorkbenchShared';
import './metric-workbench.css';
import './metric-workbench-governance.css';

export type MetricWorkbenchProps = {
  role: string; hash: string; navigate: (hash: string, replace?: boolean) => void; onTrial: TrialHandler;
  onCatalog: (id: string) => void; onLegacy: () => void; onExample: () => void;
  demoImport?: React.ReactNode; legacySources?: React.ReactNode; browserVisit?: number;
};
export type {TrialBinding} from './MetricWorkbenchModel';

export function WorkbenchTabs({role, active, navigate, publishedId}: {
  role: string; active: 'governance' | 'standards' | 'published' | 'examples'; navigate: (hash: string) => void;
  publishedId?: string;
}) {
  return <div className="mw-workbench-bar">
    <nav className="mw-tabs" aria-label="指标工作台导航">
      {canReview(role) && <RouteLink href={governanceHash()} current={active === 'governance' || active === 'standards'}
        open={navigate}>指标治理</RouteLink>}
      <RouteLink href={publishedStandardHash(publishedId)} current={active === 'published' || active === 'examples'}
        open={navigate}>标准展示</RouteLink>
    </nav>
    <RouteLink href="#semantic-management" open={navigate}>更多管理</RouteLink>
  </div>;
}

function GovernanceTabs({versions, navigate}: {versions: boolean; navigate: (hash: string) => void}) {
  return <nav className="mw-governance-tabs" aria-label="治理工作">
    <RouteLink href={governanceHash()} current={!versions} open={navigate}>来源口径</RouteLink>
    <RouteLink href={standardVersionHash()} current={versions} open={navigate}>标准版本</RouteLink>
  </nav>;
}

type SourceOption = {id: string; name: string; enabled: boolean};
function FiltersBar({filters, query, setQuery, apply, clear}: {
  filters: Filters; query: string; setQuery: (query: string) => void; apply: (filters: Filters) => void; clear: () => void;
}) {
  const sources = useWorkbenchRead<{items: SourceOption[]}>('/api/ingestion/sources');
  return <form className="mw-filters" role="search" aria-label="筛选来源口径" onSubmit={event => {
    event.preventDefault(); apply({...filters, q: query.trim()});
  }}>
    <label>搜索<input type="search" placeholder="指标、别名、看板或报表" value={query}
      onChange={event => setQuery(event.target.value)}/></label>
    <label>来源<select aria-label="来源" value={filters.source_id} onChange={event => apply({...filters, q: query.trim(), source_id: event.target.value})}>
      <option value="">全部来源</option><option value="code_metric">代码定义</option>
      {(sources.data?.items || []).filter(source => source.enabled).map(source =>
        <option key={source.id} value={source.id}>{source.name}</option>)}
    </select></label>
    <label>审核状态<select aria-label="审核状态" value={filters.status} onChange={event => apply({...filters, q: query.trim(), status: event.target.value})}>
      <option value="">全部状态</option>{Object.entries(reviewLabels).map(([value, label]) =>
        <option key={value} value={value}>{label}</option>)}
    </select></label>
    <button type="submit">搜索</button>
    {(query || filters.source_id || filters.status) && <button type="button" onClick={clear}>清空筛选</button>}
    {sources.error && <ReadState result={sources} label="来源选项"/>}
  </form>;
}

type ListProps = {
  filters: Filters; page: number; onPage: (page: number) => void; revision: number; navigate: (hash: string) => void;
};
function TopicDirectory({filters, page, onPage, revision, navigate}: ListProps) {
  const result = useWorkbenchRead<Topics>(listPath('', filters, page), revision);
  const data = result.data;
  return <section aria-label="全部指标主题"><ReadState result={result} label="主题目录"/>
    {data && <>
      <div className="mw-coverage" aria-label="当前筛选范围的来源覆盖">
        <span>来源记录 <b>{data.coverage.total}</b></span><span>已归组 <b>{data.coverage.grouped}</b></span>
        {Object.entries(specialTopics).map(([id, label]) =>
          <RouteLink key={id} href={governanceHash(id)} open={navigate}>{label} {data.coverage[id as keyof typeof specialTopics]}</RouteLink>)}
      </div>
      {data.items.length ? <div className="mw-topics">
        <div className="mw-topic-head" aria-hidden="true"><span>指标主题</span><span>别名与识别线索</span><span>来源口径</span><span>待处理</span><span/></div>
        <ul>{data.items.map(topic => <li key={topic.id}><RouteLink href={governanceHash(topic.id)} open={navigate}>
          <strong>{topic.name}</strong><span className="mw-alias">{topic.aliases.join('、') || '—'}</span>
          <span><small>来源 </small>{topic.count}</span><span><small>待处理 </small>{topic.pending}</span>
          <span className="mw-next" aria-hidden="true">›</span>
        </RouteLink></li>)}</ul></div> : <p className="mw-empty">没有符合当前条件的指标主题。</p>}
      <Pager data={data} onPage={onPage} label="主题"/>
    </>}
  </section>;
}

function TopicCandidates({topic, filters, page, onPage, revision, navigate, onTrial, refresh, notify}:
  ListProps & {topic: string; onTrial: TrialHandler; refresh: () => void; notify: (message: string) => void}) {
  const result = useWorkbenchRead<Candidates>(listPath(topic, filters, page), revision);
  const [picked, setPicked] = useState<Candidate[]>([]);
  const [compare, setCompare] = useState(false);
  const [manage, setManage] = useState(false);
  const comparison = useRef<HTMLDivElement>(null);
  const compareButton = useRef<HTMLButtonElement>(null);
  const data = result.data;
  function closeComparison() {setCompare(false); compareButton.current?.focus();}
  useEffect(() => {if (compare) comparison.current?.focus();}, [compare]);
  function choose(item: Candidate, checked: boolean) {
    setCompare(false);
    setPicked(previous => checked ? previous.length < 2 && !previous.some(row => row.id === item.id)
      ? [...previous, item] : previous : previous.filter(row => row.id !== item.id));
  }
  return <section aria-label="主题来源口径">
    <ReadState result={result} label="主题候选"/>
    {data && <>
      <header className="mw-heading"><div><h2>{data.topic.name}</h2><p>{data.total} 条符合条件的来源口径</p></div>
        {!['archived', 'unidentified'].includes(data.topic.id) && data.topic.revision != null && <button type="button" aria-expanded={manage}
          onClick={() => setManage(value => !value)}>管理主题</button>}</header>
      {manage && <TopicChangeForm topic={data.topic} cancel={() => setManage(false)} reload={refresh}
        onSaved={() => {notify('主题变更已保存。'); refresh(); navigate(governanceHash());}}
        onDenied={message => {notify(message); refresh();}}/>}
      <div className="mw-heading mw-list-tools"><h3>来源口径</h3><div className="mw-actions">
        {picked.length > 0 && <button type="button" onClick={() => {setPicked([]); setCompare(false);}}>清空选择</button>}
        <button type="button" ref={compareButton} className="mw-primary" disabled={picked.length !== 2}
          onClick={() => setCompare(true)}>对比口径（{picked.length}/2）</button></div></div>
      {picked.length > 0 && <p className="mw-muted" aria-live="polite">已选 {picked.map(item => item.name + ' · ' + item.source_name).join(' / ')}</p>}
      {compare && picked.length === 2 && <div ref={comparison} tabIndex={-1}><Comparison pair={[picked[0], picked[1]]}
        close={closeComparison} refresh={refresh}/></div>}
      {data.items.length ? <ul className="mw-candidates">{data.items.map(item => {
        const checked = picked.some(row => row.id === item.id);
        return <li key={item.id}><input type="checkbox" checked={checked} disabled={!checked && picked.length >= 2}
          aria-label={'选择 ' + item.name + ' · ' + item.source_name} onChange={event => choose(item, event.target.checked)}/>
          <article className="mw-candidate"><header className="mw-heading"><div>
            <h4><RouteLink href={governanceHash(topic, item.id)} open={navigate}>{item.name}</RouteLink></h4>
            <p>{sourceCaption(item)}{item.measure && item.measure !== item.name && ' · ' + item.measure}</p></div><SourceStates item={item}/></header>
            <dl className="mw-facts"><dt>度量</dt><dd><code>{valueText(item.formula, '待识别')}</code></dd>
              <dt>关键过滤</dt><dd>{valueText(item.filter_summary, '过滤证据待核实')}</dd>
              {item.topic_reason?.trim() && <><dt>归组依据</dt><dd>{item.topic_reason}</dd></>}
            </dl>
            <div className="mw-row-actions"><RouteLink href={governanceHash(topic, item.id)} open={navigate}>查看来源详情</RouteLink>
              <TrialControl owner={item} trial={item.trial} onTrial={onTrial}/></div>
          </article>
        </li>;
      })}</ul> : <p className="mw-empty">本主题没有符合当前条件的来源口径。</p>}
      <Pager data={data} onPage={onPage} label="来源"/>
    </>}
  </section>;
}

function SourceIndex({item, filters, page, onPage, revision, navigate}: ListProps & {item: Candidate}) {
  const list = useWorkbenchRead<Candidates>(listPath(item.topic_id, filters, page), revision);
  return <aside className="mw-version-index" aria-label="同主题来源目录">
    <div className="mw-heading"><h2>{item.topic_name}</h2></div>
    <RouteLink href={governanceHash(item.topic_id)} open={navigate}>筛选与对比来源</RouteLink>
    <ReadState result={list} label="同主题来源"/>
    {list.data && <>
      <ul>{list.data.items.map(row => <li key={row.id}>
        <RouteLink href={governanceHash(item.topic_id, row.id)} current={row.id === item.id} open={navigate}>
          <strong>{row.name}</strong><small>{sourceCaption(row)}</small>
        </RouteLink>
      </li>)}</ul>
      {!list.data.items.length && <p className="mw-muted">当前筛选没有匹配的来源。</p>}
      <Pager data={list.data} label="来源" onPage={onPage}/>
    </>}
  </aside>;
}

function Governance({topic, candidate, navigate, onTrial, onCatalog, onLegacy, notify}: {
  topic: string; candidate: string; notify: (text: string) => void;
} & Pick<MetricWorkbenchProps, 'navigate' | 'onTrial' | 'onCatalog' | 'onLegacy'>) {
  const [filters, setFilters] = useState(emptyFilters);
  const [query, setQuery] = useState('');
  const [homePage, setHomePage] = useState(1);
  const [cursor, setCursor] = useState({topic: '', page: 1});
  const [revision, setRevision] = useState(0);
  const refresh = () => setRevision(previous => previous + 1);
  const apply = useCallback((next: Filters) => {
    setFilters(next); setHomePage(1); setCursor({topic: '', page: 1});
  }, []);
  useEffect(() => {
    if (query.trim() === filters.q) return;
    const timer = window.setTimeout(() => apply({...filters, q: query.trim()}), 280);
    return () => window.clearTimeout(timer);
  }, [query, filters, apply]);
  if (candidate) return <CandidatePage key={candidate} id={candidate} topic={topic} revision={revision} navigate={navigate}
    onTrial={onTrial} onCatalog={onCatalog} notify={notify} refresh={refresh}
    renderIndex={item => <SourceIndex item={item} filters={filters} revision={revision} navigate={navigate}
      page={cursor.topic === item.topic_id ? cursor.page : 1} onPage={page => setCursor({topic: item.topic_id, page})}/>}/>;
  return <>
    {topic ? <div className="mw-breadcrumb"><RouteLink href={governanceHash()} open={navigate}>‹ 全部指标主题</RouteLink></div>
      : <header className="mw-heading"><div><h2>全部指标主题</h2><p>按业务名称查找来源，比较度量和筛选条件。</p></div>
        <button type="button" onClick={() => onLegacy()}>全部来源明细</button></header>}
    <FiltersBar filters={filters} query={query} setQuery={setQuery} apply={apply} clear={() => {setQuery(''); apply(emptyFilters);}}/>
    {topic ? <TopicCandidates key={JSON.stringify([topic, filters, revision])} topic={topic} filters={filters}
      page={cursor.topic === topic ? cursor.page : 1} onPage={page => setCursor({topic, page})}
      revision={revision} navigate={navigate} onTrial={onTrial} refresh={refresh} notify={notify}/>
      : <><TopicDirectory filters={filters} page={homePage} onPage={setHomePage} revision={revision} navigate={navigate}/>
        <LegacyDirectory onCatalog={onCatalog} revision={revision}/></>}
  </>;
}

function WorkbenchPage({role, hash, navigate, onTrial, onCatalog, onLegacy, onExample, demoImport, legacySources, browserVisit}: MetricWorkbenchProps) {
  const reviewer = canReview(role);
  const route = parseWorkbenchHash(hash);
  const display = !reviewer || !!route.published;
  const standardId = route.standardId || '';
  const legacy = !display && route.legacySources;
  let redirect = '';
  if (!reviewer && !route.published) redirect = publishedStandardHash(standardId);
  else if (!display && hash.split('?')[0] === '#governed-metrics') redirect = standardVersionHash(standardId);
  useEffect(() => {if (redirect) navigate(redirect, true);}, [navigate, redirect]);
  const [notice, setNotice] = useState('');
  const heading = useRef<HTMLHeadingElement>(null);
  const lastHash = useRef(hash);
  useEffect(() => {
    if (lastHash.current !== hash && !standardId && !route.candidate) heading.current?.focus();
    lastHash.current = hash;
  }, [hash, standardId, route.candidate]);
  return <><div className={'metric-workbench' + (legacy ? ' mw-legacy-header' : '')}>
    <WorkbenchTabs role={role} active={display ? 'published' : 'governance'} navigate={navigate}/>
    {!display && <>
      {!legacy && <header className="mw-heading mw-title"><div><h1 tabIndex={-1} ref={heading}>指标治理</h1>
        <p>{route.standards ? '管理已采纳的标准版本，查看每次上架和下架的记录。' : '按主题对照来源定义、计算公式和筛选条件。'}</p>
      </div>{!route.standards && !route.candidate && demoImport}</header>}
      <GovernanceTabs versions={route.standards} navigate={navigate}/>
    </>}
    {notice && <div className="mw-state" role="status">{notice}<button type="button" onClick={() => setNotice('')}>关闭提示</button></div>}
    {/* Opening a bookmark or using browser history rechecks live publications and access. In-page card selection keeps its search state. */}
    {display ? <PublishedStandards key={browserVisit} standardId={route.published?.id || standardId} reviewer={reviewer}
      navigate={target => target === '#metric-examples' ? onExample() : navigate(target)} onTrial={onTrial}/>
      : legacy ? <div className="mw-breadcrumb">
        <RouteLink href={governanceHash()} open={navigate}>返回来源口径</RouteLink><span>旧来源目录 · 按来源快照管理上下架</span>
      </div>
      : route.standards ? <Standards standardId={standardId} onTrial={onTrial} navigate={navigate} notify={setNotice}/>
      : <Governance topic={route.topic} candidate={route.candidate} navigate={navigate} onTrial={onTrial}
        onCatalog={onCatalog} onLegacy={onLegacy} notify={setNotice}/>}
  </div>{legacy && <section className="mw-legacy-source-panel" aria-label="旧来源目录管理">{legacySources}</section>}</>;
}

export function MetricWorkbench(props: MetricWorkbenchProps) {
  return <WorkbenchPage key={props.role} {...props}/>;
}
