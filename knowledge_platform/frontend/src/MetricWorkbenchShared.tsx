import React, {useId, useState} from 'react';
import type {ReactNode} from 'react';
import {checkTrial, emptyFilters, listPath, reviewLabel, sourceLabel, valueText} from './MetricWorkbenchModel';
import type {Candidate, Page, TopicRef, Topics, Trial, TrialHandler, TrialOwner} from './MetricWorkbenchModel';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import type {WorkbenchWrite} from './MetricWorkbenchApi';

export function RouteLink({href, open, current, children}: {
  href: string; open: (hash: string) => void; current?: boolean; children: ReactNode;
}) {
  return <a href={href} aria-current={current ? 'page' : undefined} onClick={event => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    open(href);
  }}>{children}</a>;
}

export function ReadState({result, label}: {
  result: {loading: boolean; error: string; retry: () => void}; label: string;
}) {
  if (result.loading) return <p className="mw-state" role="status">正在读取{label}…</p>;
  if (result.error) return <div className="mw-state" role="alert"><span>{label}读取失败。{result.error}</span>
    <button type="button" onClick={result.retry}>重新读取{label}</button></div>;
  return null;
}

export function Pager({data, onPage, label}: {
  data: Pick<Page<unknown>, 'total' | 'page' | 'page_size'>; onPage: (page: number) => void; label: string;
}) {
  const pages = Math.max(1, Math.ceil(data.total / Math.max(1, data.page_size)));
  return <nav className="mw-pager" aria-label={label + '分页'}>
    <span>{data.total} {label === '主题' ? '个主题' : '条记录'} · 第 {data.page} / {pages} 页</span>
    <button type="button" disabled={data.page <= 1} onClick={() => onPage(data.page - 1)}>上一页</button>
    <button type="button" disabled={data.page >= pages} onClick={() => onPage(data.page + 1)}>下一页</button>
  </nav>;
}

export function TrialControl({trial, owner, onTrial, label = '试算'}: {trial?: Trial; owner: TrialOwner; onTrial: TrialHandler; label?: string}) {
  const checked = checkTrial(trial, owner);
  const description = useId();
  return <div className="mw-inline mw-trial">
    <button type="button" className="ms-trial" disabled={!checked.ready} aria-describedby={!checked.ready ? description : undefined}
      onClick={() => { if (checked.ready) onTrial(checked.metricId, checked.binding); }}>{label}</button>
    {!checked.ready && <span id={description} className="mw-muted">{checked.reason}</span>}
  </div>;
}

export function SourceStates({item}: {item: Candidate}) {
  const published = item.publication?.status;
  const state = sourceLabel(item.source_state);
  const oldVersion = published === 'published' &&
    (item.publication?.content_hash ? item.publication.content_hash !== item.content_hash : item.source_state === 'pending_review');
  const publication = oldVersion ? '旧版来源已上架' : published ? sourceLabel(published) : '';
  return <div className="mw-tags">
    {item.review_status && <span className="mw-tag">{reviewLabel(item.review_status)}</span>}
    {state && <span>{state}</span>}
    {publication && publication !== state && <span>{publication}</span>}
  </div>;
}

export function Facts({items}: {items: [string, ReactNode][]}) {
  return <dl className="mw-facts">{items.map(([label, content]) =>
    <React.Fragment key={label}><dt>{label}</dt><dd>{content}</dd></React.Fragment>)}</dl>;
}

export function Evidence({value}: {value: unknown}) {
  const entries = value == null ? [] : Array.isArray(value) ? value : [value];
  if (!entries.length) return <p className="mw-muted">该版本缺少原始证据。</p>;
  return <ul className="mw-records">{entries.map((entry, index) => {
    if (typeof entry !== 'object' || entry === null) return <li key={index}><pre>{valueText(entry)}</pre></li>;
    const record = entry as Record<string, unknown>;
    const title = [record.kind, record.path || record.external_key || record.name, record.locator]
      .filter(value => typeof value === 'string' && value).join(' · ');
    return <li key={index}><details><summary>{title || '证据 ' + (index + 1)}</summary>
      <pre>{valueText(record)}</pre></details></li>;
  })}</ul>;
}

export function WriteControls({write, label, refresh, cancel}: {
  write: WorkbenchWrite; label: string; refresh: () => void; cancel?: () => void;
}) {
  const busy = write.state === 'sending';
  const blocked = write.state === 'stale' || write.state === 'denied';
  return <>{write.error && <p className="mw-state" role="alert">{write.error}</p>}
    <div className="mw-actions">
      <button type="submit" className="mw-primary" disabled={blocked || busy}>
        {busy ? '正在保存…' : write.state === 'uncertain' ? '重试同一请求' : label}</button>
      {(blocked || write.state === 'uncertain') && <button type="button" onClick={refresh}>重新读取版本</button>}
      {cancel && <button type="button" disabled={busy} onClick={cancel}>取消</button>}
    </div></>;
}

export function TopicPicker({currentId, value, onPick, allowUngrouped = false}: {
  currentId: string; value: TopicRef | null; onPick: (topic: TopicRef | null) => void; allowUngrouped?: boolean;
}) {
  const [q, setQ] = useState('');
  const [page, setPage] = useState(1);
  const result = useWorkbenchRead<Topics>(listPath('', {...emptyFilters, q}, page));
  const eligible = (result.data?.items || []).filter(topic => topic.id !== currentId && topic.id !== 'archived'
    && topic.id !== 'unidentified' && (allowUngrouped || topic.id !== 'unassigned'));
  const options: TopicRef[] = [...eligible];
  if (allowUngrouped && currentId !== 'unassigned' && !options.some(option => option.id === 'unassigned')
    && (!q.trim() || '待归组'.includes(q.trim()))) options.unshift({id: 'unassigned', name: '待归组'});
  if (value && !options.some(option => option.id === value.id)) options.unshift(value);
  return <div className="mw-picker">
    <label>查找目标主题<input type="search" value={q} onChange={event => {setQ(event.target.value); setPage(1);}}/></label>
    <label>目标主题<select aria-label="目标主题" required value={value?.id || ''} onChange={event =>
      onPick(options.find(topic => topic.id === event.target.value) || null)}>
      <option value="">请选择主题</option>
      {options.map(topic => <option key={topic.id} value={topic.id}>{topic.name}</option>)}
    </select></label>
    <ReadState result={result} label="可选主题"/>
    {result.data && result.data.total > result.data.page_size && <Pager data={result.data} onPage={setPage} label="可选主题"/>}
  </div>;
}
