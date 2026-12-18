import React, {useEffect, useRef, useState} from 'react';
import {MetricFilterRules} from './MetricFilterRules';
import {MetricDetailTabs} from './MetricShowcase';
import {PublishedEvidence, PublishedGraph, PublishedMapping} from './PublishedStandardDetail';
import {governanceHash, kindLabels, publicationPath, publishedLabels, publishedStandardHash, standardVersionHash, valueText, workbenchRoot} from './MetricWorkbenchModel';
import type {AuditRow, Standard, TrialHandler} from './MetricWorkbenchModel';
import {useWorkbenchRead, useWorkbenchWrite} from './MetricWorkbenchApi';
import {Evidence, Facts, ReadState, RouteLink, TrialControl, WriteControls} from './MetricWorkbenchShared';
import {AuditTrail} from './MetricWorkbenchEvidence';

export {StandardSources} from './MetricWorkbenchEvidence';

function PendingRelations({rows, version, navigate}: {rows: AuditRow[]; version: number; navigate: (hash: string) => void}) {
  if (!rows.length) return null;
  return <section className="mw-pending" aria-label="待复核的来源与视图">
    <h4>待复核的来源与视图 · {rows.length}</h4>
    <p className="mw-muted">主来源已修订。下列关系沿用上一版的审核证据，需逐项核对是否适用于 v{version}。</p>
    <ul className="mw-records">{rows.map((row, index) => {
      const id = typeof row.id === 'string' ? row.id : '';
      const relation = row.relation === 'view' ? '分析视图' : row.relation === 'link' ? '等价来源' : valueText(row.relation);
      return <li key={id || index}><div className="mw-inline"><strong>{valueText(row.name || id)}</strong>
        <span>{relation}</span>{row.dimension != null && <span>维度 · {valueText(row.dimension)}</span>}</div>
        <p>原标准 v{valueText(row.previous_version)} · 来源审核 v{valueText(row.review_version)}</p>
        {row.source_name != null && <p className="mw-muted">{valueText(row.source_name)}</p>}
        <details><summary>上次确认依据</summary>
          <Facts items={[['来源版本', <code>{valueText(row.content_hash)}</code>], ['适用范围', valueText(row.scope)],
            ['审核人', valueText(row.actor)], ['审核理由', valueText(row.reason)]]}/>
          <Evidence value={row.evidence}/>
        </details>
        {id && <RouteLink href={governanceHash(typeof row.topic_id === 'string' ? row.topic_id : '', id)} open={navigate}>复核当前来源</RouteLink>}
      </li>;
    })}</ul>
  </section>;
}

function StandardHistory({id}: {id: string}) {
  const [open, setOpen] = useState(false);
  const [version, setVersion] = useState<number | null>(null);
  const path = workbenchRoot + '/standards/' + encodeURIComponent(id);
  const history = useWorkbenchRead<{items: AuditRow[]}>(open ? path + '/history' : null);
  const snapshot = useWorkbenchRead<Standard>(open && version != null ? path + '?version=' + version : null);
  const item = snapshot.data;
  return <section className="mw-divider" aria-label="标准版本历史">
    <button type="button" aria-expanded={open} onClick={() => {setOpen(value => !value); setVersion(null);}}>
      {open ? '收起版本历史' : '查看标准版本历史'}</button>
    {open && <><ReadState result={history} label="标准版本历史"/>
      {history.data && <AuditTrail items={history.data.items} openVersion={setVersion}/>}
      <ReadState result={snapshot} label="历史定义"/>
      {item && item.id === id && item.version === version && <section className="mw-history-snapshot" aria-label="历史定义">
        <div className="mw-heading"><h4>{item.name} · v{item.version}</h4><button type="button" onClick={() => setVersion(null)}>收起历史定义</button></div>
        <Facts items={[['当时的目录状态', publishedLabels[item.publication.status]], ['适用场景', valueText(item.usage)],
          ['业务定义', valueText(item.definition)], ['单位 / 粒度', [valueText(item.unit), valueText(item.grain)].join(' / ')],
          ['计算公式', <code>{valueText(item.formula)}</code>],
          ['已确认的来源', valueText(item.sources.map(row => valueText(row.name || row.id) + ' · 审核 v' + valueText(row.review_version)))],
          ['已确认的分析视图', valueText(item.views.map(row => [row.name || row.id, row.dimension].filter(Boolean).join(' · ')), '暂无')],
          ['固定的上游版本', valueText(item.dependencies.map(row => valueText(row.name || row.id) + ' · v' + valueText(row.version)), '暂无')]]}/>
        <MetricFilterRules analysis={item.filter_analysis} legacyFilters={item.filters}/>
      </section>}
      {item && (item.id !== id || item.version !== version) && <p className="mw-state" role="alert">返回的定义与所选版本不一致，请重新读取历史。</p>}
    </>}
  </section>;
}

type PublicationAction = 'publish' | 'withdraw';
function PublicationForm({item, action, onSaved, refresh, onDenied, cancel}: {
  item: Standard; action: PublicationAction; onSaved: () => void; refresh: () => void; onDenied: (message: string) => void; cancel: () => void;
}) {
  const [reason, setReason] = useState('');
  const write = useWorkbenchWrite(publicationPath(item.id), onSaved, onDenied);
  const verb = action === 'withdraw' ? '下架' : item.publication.status === 'withdrawn' ? '重新上架' : '上架';
  return <form aria-label={verb + '标准版本'} className="mw-form" onSubmit={event => {
    event.preventDefault();
    if (reason.trim()) void write.submit({action, reason: reason.trim(), expected_version: item.version});
  }}>
    <h4>{verb}「{item.name}」</h4>
    <p className="mw-muted">当前标准版本 v{item.version}。{action === 'publish'
      ? '确认后，有来源权限的读者可在标准展示中查看。' : '确认后，标准展示将撤下当前上架的 v' + (item.publication.published_version ?? item.version) + '。'}</p>
    <fieldset disabled={write.state !== 'idle'}><label>{verb}理由<textarea required value={reason}
      onChange={event => setReason(event.target.value)} rows={2}/></label></fieldset>
    <WriteControls write={write} label={'确认' + verb} refresh={refresh} cancel={cancel}/>
  </form>;
}


function StandardCard({item, focusDetail, onTrial, navigate, refresh, notify}: {
  item: Standard; focusDetail: boolean; onTrial: TrialHandler; navigate: (hash: string) => void;
  refresh: () => void; notify: (text: string) => void;
}) {
  const [action, setAction] = useState<PublicationAction | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {if (focusDetail && !document.activeElement?.matches('input[type="search"]')) heading.current?.focus();}, [focusDetail]);
  const published = item.publication.status;
  const live = item.publication.published_version ?? (published === 'published' ? item.version : null);
  function reset() {setAction(null); refresh();}
  return <><article className="mw-surface mw-standard" aria-label={item.name}>
    <header className="mw-heading"><div><h3 ref={heading} tabIndex={-1}>{item.name}</h3>
      <p>{item.topic_name || item.topic_id} · {kindLabels[item.kind] || item.kind} · v{item.version}</p></div>
      <span className="mw-tag">{publishedLabels[published] || published}</span></header>
    {live != null && live !== item.version && <p className="mw-muted">目录当前展示 v{live}</p>}
    {action ? <PublicationForm item={item} action={action} refresh={reset} cancel={() => setAction(null)}
      onSaved={() => {
        notify(action === 'withdraw' ? '标准已下架。' : published === 'withdrawn' ? '标准已重新上架。' : '标准已上架。');
        if (!focusDetail) navigate(standardVersionHash(item.id));
        reset();
      }}
      onDenied={message => {notify(message); reset();}}/>
      : <div className="mw-actions mw-publication-actions">
        {(published === 'draft' || published === 'withdrawn') && <button className="mw-primary" type="button"
          onClick={() => setAction('publish')}>{published === 'withdrawn' ? '重新上架' : '上架'}</button>}
        {live != null && <><button type="button" onClick={() => setAction('withdraw')}>下架</button>
          <RouteLink href={publishedStandardHash(item.id)} open={navigate}>查看标准展示</RouteLink></>}
      </div>}
    <p className="mw-definition">{valueText(item.definition)}</p>
    <MetricDetailTabs mapping={<>
      <Facts items={[['单位 / 粒度', [valueText(item.unit), valueText(item.grain)].join(' / ')]]}/>
      <PublishedMapping item={item}/>
      {!!item.downstreams?.length && <section className="mw-divider"><h4>引用本指标的下游</h4><ul className="mw-records">
        {item.downstreams.map((row, index) => <li key={index}>{valueText(row.name || row.id)} · v{valueText(row.version)}
          {row.dependency_version != null && ' · 引用本指标 v' + valueText(row.dependency_version)}</li>)}</ul></section>}
    </>} evidence={<PublishedEvidence item={item} reviewer navigate={navigate}/>} review={<>
      <Facts items={[['业务审核', '已采纳为标准'], ['目录状态', publishedLabels[published] + ' · v' + item.version],
        ['生效上架版本', live == null ? '暂无' : 'v' + live]]}/>
      <PendingRelations rows={item.pending_relations || []} version={item.version} navigate={navigate}/>
      <StandardHistory id={item.id}/>
    </>}/>
    <div className="mw-divider"><TrialControl trial={item.trial} owner={{id: item.id, version: item.version}} onTrial={onTrial}/></div>
  </article><section className="ms-graph" aria-label={item.name + '的指标依赖与证据'}><h3>指标依赖与证据</h3>
    <PublishedGraph item={item}/>
  </section></>;
}

type CatalogItem = {id: string; label: string; directory_only?: boolean; source_changed?: boolean};
export function LegacyDirectory({onCatalog, revision}: {
  onCatalog: (id: string) => void; revision: number;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState('');
  const [limit, setLimit] = useState(25);
  const result = useWorkbenchRead<{items: CatalogItem[]}>(open ? '/api/ecommerce/catalog?include_directory=true' : null, revision);
  const accessible = result.data?.items.filter(row => row.directory_only === true);
  const sources = (accessible || []).filter(row => [row.id, row.label]
    .some(value => value?.toLocaleLowerCase().includes(q.trim().toLocaleLowerCase())));
  return <section className="mw-surface mw-legacy"><h3><button className="mw-legacy-toggle" type="button"
    aria-expanded={open} onClick={() => setOpen(value => !value)}>已上架来源（旧目录）<span aria-hidden="true">{open ? '−' : '+'}</span></button></h3>
    {open && <><label>查找已上架来源<input type="search" value={q} onChange={event => {setQ(event.target.value); setLimit(25);}}/></label>
      <ReadState result={result} label="已上架来源"/>
      {accessible && <><p className="mw-muted">{sources.length} 条当前可见的已上架来源</p>
        <ul className="mw-records">{sources.slice(0, limit).map(row => <li key={row.id}>
          <button className="mw-text-button" type="button" onClick={() => onCatalog(row.id)}>{row.label}</button>
          {row.source_changed && <span className="mw-muted"> · 展示上次上架版本</span>}</li>)}</ul>
        {sources.length > limit && <button type="button" onClick={() => setLimit(previous => previous + 25)}>显示更多来源</button>}</>}
    </>}
  </section>;
}

export function Standards({standardId, onTrial, navigate, notify}: {
  standardId: string; onTrial: TrialHandler;
  navigate: (hash: string) => void; notify: (message: string) => void;
}) {
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState('');
  const refresh = () => setRevision(previous => previous + 1);
  const result = useWorkbenchRead<{items: Standard[]}>(workbenchRoot + '/standards', revision);
  const items = result.data?.items || [];
  const term = query.trim().toLocaleLowerCase();
  const matches = items.filter(row => [row.name, row.id, row.topic_name, row.topic_id]
    .some(value => value?.toLocaleLowerCase().includes(term)));
  const groups = new Map<string, Standard[]>();
  for (const row of matches) {
    const group = groups.get(row.topic_id);
    if (group) group.push(row);
    else groups.set(row.topic_id, [row]);
  }
  const selected = standardId ? matches.find(row => row.id === standardId) : matches[0];
  const unavailable = !!standardId && !items.some(row => row.id === standardId);
  return <section aria-label="标准版本">
    <ReadState result={result} label="标准版本"/>
    {result.data && <div className="mw-version-layout">
      <aside className="mw-version-index" aria-label="按业务主题查找标准">
        <div className="mw-heading"><h2>业务主题</h2><button type="button" onClick={refresh}>刷新指标</button></div>
        <label>查找标准<input type="search" placeholder="名称、主题或指标编码" value={query}
          onChange={event => setQuery(event.target.value)}/></label>
        {Array.from(groups, ([topic, rows]) => <section key={topic}>
          <h3>{rows[0].topic_name || topic}</h3>
          <ul>{rows.map(row => <li key={row.id}>
            <RouteLink href={standardVersionHash(row.id)} open={navigate} current={selected?.id === row.id}>
              <strong>{row.name}</strong><small>{publishedLabels[row.publication.status]} · v{row.version}</small>
            </RouteLink>
          </li>)}</ul>
        </section>)}
        {!matches.length && <p className="mw-muted">{term ? '没有匹配的标准。' : '暂无标准版本。'}</p>}
      </aside>
      <div className="mw-version-detail">{unavailable ? <p className="mw-state" role="status">该标准当前不可见。
        <RouteLink href={standardVersionHash()} open={navigate}>查看全部标准版本</RouteLink></p>
        : selected ? <StandardCard key={selected.id + '/' + selected.version} item={selected} focusDetail={!!standardId}
          navigate={navigate} onTrial={onTrial} refresh={refresh} notify={notify}/>
        : <p className="mw-empty">{term ? '请调整筛选条件或选择匹配的标准。' :
          <>采纳来源口径后，可在这里查看标准版本。 <RouteLink href={governanceHash()} open={navigate}>查看来源口径</RouteLink></>}</p>}
      </div>
    </div>}
  </section>;
}
