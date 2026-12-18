import {useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode} from 'react';
import {SearchOutlined} from '@ant-design/icons';
import {MetricFamilyCards, type MetricFamilyCard} from './MetricFamilyCards';
import './metric-showcase.css';

export type ShowcaseDetail = {
  key: string;
  title: string;
  meta: ReactNode;
  badge?: ReactNode;
  definition: ReactNode;
  trial?: ReactNode;
  mapping: ReactNode;
  evidence: ReactNode;
  review: ReactNode;
  graph: ReactNode;
};

type ShowcaseProps = {
  title: string;
  summary?: string;
  actions?: ReactNode;
  search: string;
  onSearch: (text: string) => void;
  searchLabel: string;
  topics: {id: string; label: string; count: number}[];
  topicId: string;
  onTopic: (id: string) => void;
  familyLabel: string;
  cards: MetricFamilyCard[];
  selectedId: string;
  onSelect: (id: string) => void;
  onOpen: (id: string) => void;
  trialFor: (id: string) => ReactNode;
  detail?: ShowcaseDetail;
  state?: ReactNode;
};

const detailTabs = [
  {id: 'mapping', label: '定义与映射'},
  {id: 'evidence', label: '来源证据'},
  {id: 'review', label: '审核状态'},
] as const;

export function MetricDetailTabs({mapping, evidence, review, title = '指标详情'}:
  Pick<ShowcaseDetail, 'mapping' | 'evidence' | 'review'> & {title?: string}) {
  const uid = useId();
  const [active, setActive] = useState(0);
  const buttons = useRef<(HTMLButtonElement | null)[]>([]);
  const panels = {mapping, evidence, review};
  function navigateTabs(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    let next: number;
    switch (event.key) {
      case 'ArrowRight': next = (index + 1) % detailTabs.length; break;
      case 'ArrowLeft': next = (index + detailTabs.length - 1) % detailTabs.length; break;
      case 'Home': next = 0; break;
      case 'End': next = detailTabs.length - 1; break;
      default: return;
    }
    event.preventDefault();
    setActive(next);
    buttons.current[next]?.focus();
  }
  return <div className="ms-detail-tabs">
    <div className="ms-tabs" role="tablist" aria-label={title}>
      {detailTabs.map(({id, label}, index) => <button key={id} type="button" role="tab"
        ref={el => {buttons.current[index] = el;}} id={uid + '-tab-' + id}
        aria-controls={uid + '-panel-' + id} aria-selected={index === active} tabIndex={index === active ? 0 : -1}
        onClick={() => setActive(index)} onKeyDown={event => navigateTabs(event, index)}>{label}</button>)}
    </div>
    {detailTabs.map(({id}, index) => <section key={id} className="ms-panel" role="tabpanel" tabIndex={0}
      id={uid + '-panel-' + id} aria-labelledby={uid + '-tab-' + id} hidden={index !== active}>
      {index === active && panels[id]}
    </section>)}
  </div>;
}

function SelectedDetail({detail, headingId}: {detail: ShowcaseDetail; headingId: string}) {
  return <>
    <article className="ms-detail" aria-label={detail.title + '详情'}>
      <header className="ms-detail-head">
        <div><div className="ms-name"><h2 id={headingId} tabIndex={-1}>{detail.title}</h2>
          {detail.badge && <span className="ms-badge">{detail.badge}</span>}</div>
          <div className="ms-meta">{detail.meta}</div></div>
        {detail.trial && <div className="ms-detail-trial">{detail.trial}</div>}
      </header>
      <div className="ms-definition">{detail.definition}</div>
      <MetricDetailTabs mapping={detail.mapping} evidence={detail.evidence} review={detail.review}/>
    </article>
    <section className="ms-graph" aria-label={detail.title + '的指标依赖与证据'}>
      <h3>指标依赖与证据</h3>{detail.graph}
    </section>
  </>;
}

export function MetricShowcase({title, summary, actions, search, onSearch, searchLabel, topics, topicId, onTopic,
  familyLabel, cards, selectedId, onSelect, onOpen, trialFor, detail, state}: ShowcaseProps) {
  const headingId = useId();
  const focusAfterChoice = useRef<string | null>(null);
  function choose(id: string, change: (id: string) => void) {
    if (id === selectedId && detail) document.getElementById(headingId)?.focus();
    else focusAfterChoice.current = id;
    change(id);
  }
  useEffect(() => {
    if (detail && focusAfterChoice.current === selectedId) {
      focusAfterChoice.current = null;
      document.getElementById(headingId)?.focus();
    }
  }, [detail, selectedId, headingId]);
  return <section className="metric-showcase" aria-label={title}>
    <header className="ms-page-head">
      <div><h1>{title}</h1>{summary && <p className="ms-summary">{summary}</p>}</div>
      {actions && <div className="ms-actions">{actions}</div>}
    </header>
    <div className="ms-toolbar">
      <div className="ms-topics" role="group" aria-label="业务主题"><span className="ms-toolbar-label">业务主题</span>
        {topics.map(topic => <button type="button" key={topic.id} className="ms-topic"
          aria-pressed={topicId === topic.id} onClick={() => onTopic(topic.id)}>{topic.label}
          <span className="ms-count">{topic.count}</span></button>)}
      </div>
      <div className="ms-search" role="search" aria-label={searchLabel}>
        <SearchOutlined aria-hidden="true"/>
        <input type="text" inputMode="search" aria-label={searchLabel} placeholder="查找指标或编码" value={search}
          onChange={event => onSearch(event.target.value)}/>
      </div>
    </div>
    <div className="ms-content">
      {state}
      {cards.length > 0 && <MetricFamilyCards label={familyLabel} cards={cards} selectedId={selectedId}
        onSelect={id => choose(id, onSelect)} onOpen={id => choose(id, onOpen)} trialFor={trialFor}/>}
      {detail && <SelectedDetail key={selectedId + '/' + detail.key} detail={detail} headingId={headingId}/>}
      {!detail && !state && cards.length === 0 && <p className="ms-empty" role="status">{search.trim()
        ? '没有匹配的指标，请更换名称或编码。' : '暂无可展示的指标。'}</p>}
    </div>
  </section>;
}
