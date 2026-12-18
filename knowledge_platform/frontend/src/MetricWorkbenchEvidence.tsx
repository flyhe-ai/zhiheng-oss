import React, {useEffect, useRef, useState} from 'react';
import type {ReactNode} from 'react';
import {MetricFilterRules, snapshotFilterRules} from './MetricFilterRules';
import {MetricDetailTabs} from './MetricShowcase';
import {MetricSnapshotGraph, type SnapshotEdge, type SnapshotNode} from './MetricSnapshotGraph';
import {isMetricProof, lineageProof, MetricHandoffEvidence} from './MetricHandoffEvidence';
import {candidatePath, decisionLabels, governanceHash, reviewLabel, sourceCaption, standardVersionHash, valueText} from './MetricWorkbenchModel';
import type {AuditRow, Candidate, CandidateDetail, Decision, FilterAnalysis, TrialHandler} from './MetricWorkbenchModel';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import {canAdoptSource, DecisionForm} from './MetricWorkbenchDecision';
import {Evidence, Facts, ReadState, RouteLink, SourceStates, TrialControl} from './MetricWorkbenchShared';

export function AuditTrail({items, openVersion, navigate}: {items: AuditRow[]; openVersion?: (version: number) => void;
  navigate?: (hash: string) => void}) {
  if (!items.length) return <p className="mw-muted">暂无历史记录。</p>;
  return <ol className="mw-records">{items.map((row, index) => {
    const action = String(row.action || row.decision || row.event || '');
    const label = decisionLabels[action as Decision] || ({publish: '上架', withdraw: '下架', target_revised: '主来源修订，关系待复核',
      confirm_existing: '确认对应已有口径', new_candidate: '登记来源候选', requires_modeling: '转入建模', reject: '退回来源',
      legacy_review: '来源审核记录'} as Record<string, string>)[action] || action;
    const category = row.kind === 'legacy_publication' ? '来源目录' : row.kind === 'legacy_decision' ? '原来源审核'
      : row.kind === 'review' ? '工作台审核' : '';
    const stamp = row.at ?? row.created_at ?? row.created;
    const date = typeof stamp === 'number' ? new Date(stamp < 1e12 ? stamp * 1000 : stamp).toLocaleString('zh-CN')
      : valueText(stamp, '');
    const version = row.review_version ?? row.version ?? row.expected_version;
    return <li key={index}><div className="mw-inline"><strong>{label || '审核记录'}</strong>{category && <span>{category}</span>}
      <span>{valueText(row.actor ?? row.reviewer ?? row.created_by, '')}</span><span>{date}</span>
      {version != null && <span>版本 {valueText(version)}</span>}</div>
      {row.reason != null && <p>{valueText(row.reason)}</p>}
      {row.source_changed === true && <p className="mw-muted">该记录对应先前的来源版本。</p>}
      {openVersion && typeof version === 'number' && <button type="button" onClick={() => openVersion(version)}>查看 v{version} 定义</button>}
      {navigate && row.kind === 'review' && typeof row.standard_id === 'string' && row.standard_id &&
        <RouteLink href={standardVersionHash(row.standard_id)} open={navigate}>查看本次审核对应的标准</RouteLink>}
      <details><summary>版本与记录原文</summary><pre>{valueText(row)}</pre></details></li>;
  })}</ol>;
}

export function StandardSources({rows, views, reviewer, navigate}: {
  rows: AuditRow[]; views?: boolean; reviewer: boolean; navigate: (hash: string) => void;
}) {
  return <section className="mw-divider"><h4>{views ? '已确认的分析视图' : '已确认的来源'} · {rows.length}</h4>
    {rows.length === 0 ? <p className="mw-muted">暂无记录。</p> : <ul className="mw-records">{rows.map((row, index) => {
      const candidate = typeof row.id === 'string' ? row.id : '';
      return <li key={index}><strong>{valueText(row.name || row.source_name || candidate)}</strong>
        <Facts items={[
          ['出处', valueText(row.source_name)], ...(views ? [['分析维度', valueText(row.dimension)]] as [string, string][] : []),
          ['来源版本', <code>{valueText(row.content_hash)}</code>], ['审核版本', valueText(row.review_version ?? row.version)],
          ['审核人', valueText(row.actor)], ['审核理由', valueText(row.reason)],
          ...(row.scope ? [['适用范围', valueText(row.scope)]] as [string, string][] : []),
        ]}/>
        {row.source_changed === true && <p className="mw-muted">来源已有更新，此处展示审核时固定的版本。</p>}
        {row.review_changed === true && row.source_changed !== true && <p className="mw-muted">该来源的审核已有后续记录。</p>}
        <details><summary>查看已确认的来源快照</summary><pre>{valueText(row)}</pre></details>
        {reviewer && candidate && <RouteLink href={governanceHash(typeof row.topic_id === 'string' ? row.topic_id : '', candidate)}
          open={navigate}>查看当前来源口径</RouteLink>}
      </li>;
    })}</ul>}
  </section>;
}

const graphRecord = (value: unknown): AuditRow => value && typeof value === 'object' && !Array.isArray(value)
  ? value as AuditRow : {};

/** Both pages supply the lineage and rules from the snapshot being displayed. */
export function sourceSnapshotGraph(focus: SnapshotNode, input: {
  detail?: unknown; origin?: unknown; tables?: string[]; formula?: unknown; time?: unknown;
  analysis?: FilterAnalysis | null; filters?: unknown;
}) {
  const nodes = [focus];
  const edges: SnapshotEdge[] = [];
  const add = (node: SnapshotNode, relation: string, parent = focus.id) => {
    nodes.push(node);
    edges.push({source: parent, target: node.id, label: relation});
  };
  const source = graphRecord(input.detail);
  const lineage = graphRecord(source.lineage);
  const proof = lineageProof(input.detail);
  const branches = isMetricProof(proof) ? proof.branches : [];
  const listed = input.tables ?? source.tables ?? lineage.tables;
  const tables = [...new Set([...(Array.isArray(listed) ? listed : []), ...branches.map(branch => branch.table)]
    .filter((table): table is string => typeof table === 'string' && !!table.trim()))];
  function columnOn(table: string, value: unknown) {
    if (typeof value !== 'string') return '';
    const parts = value.trim().split('.');
    const field = parts.pop() || '';
    if (!/^(?:[a-z_][\w$]*|`[^`]+`)$/i.test(field)) return '';
    if (!parts.length) return tables.length === 1 ? field : '';
    const owner = parts.join('.').replaceAll('`', '').toLowerCase();
    const matches = tables.filter(name => {
      const fullName = name.replaceAll('`', '').toLowerCase();
      return fullName === owner || fullName.endsWith('.' + owner);
    });
    return matches.length === 1 && matches[0] === table ? field : '';
  }

  for (const table of tables) {
    const id = 'table:' + table;
    const branch = branches.find(row => row.table === table);
    const partition = columnOn(table, source.partition_column || lineage.partition_column);
    const tableDetail = [table, partition && '快照分区 ' + partition, branch?.entity, branch?.deduplication, ...(branch?.filters || []),
      tables.length === 1 && lineage.excluded_source === true ? '冻结来源已标记该表为排除来源。' : ''];
    add({id, label: table, kind: '来源表', tone: 'table', detail: tableDetail.filter(Boolean).join('\n')}, '基于表');
    // A report measure or a SQL target column can be an output alias.
    const measure = input.origin === 'code_metric' && !lineage.target_table ? lineage.measure : undefined;
    const field = columnOn(table, lineage.field || measure);
    const fields = branch?.fields || (field ? [field] : []);
    if (fields.length) {
      add({id: 'fields:' + table, label: fields.length === 1 ? fields[0] : '分支字段 · ' + fields.length + ' 个',
        kind: '计算字段', tone: 'field', detail: [table, ...fields, branch?.deduplication || valueText(input.formula, '')]
          .filter(Boolean).join('\n')}, branch ? '来源字段' : '计算字段', id);
    }
    const eventTime = columnOn(table, lineage.event_time || input.time);
    if (eventTime) add({id: 'time:' + table, label: eventTime, kind: '业务时间字段', tone: 'field',
      detail: table + ' · ' + eventTime}, '业务时间', id);
  }

  const rules = snapshotFilterRules(input.analysis, input.filters ?? lineage.filters);
  if (!rules.length) {
    for (const branch of branches) {
      for (const expression of branch.filters) rules.push({kind: 'where', title: branch.table + ' · 分支筛选', expression});
    }
  }
  if (rules.length) {
    const predicates = rules.every(rule => ['metric', 'where', 'having', 'qualify'].includes(rule.kind));
    const kind = predicates ? '筛选与计入条件' : '来源计算规则';
    const expression = rules[0].expression;
    const label = rules.length === 1 && expression.length <= 42 && !/[\r\n]/.test(expression)
      ? expression : kind + ' · ' + rules.length + ' 条';
    const detail = rules.map(rule => rule.title + '\n' + rule.expression);
    if (input.analysis?.status === 'partial') detail.push('部分解析');
    detail.push(...(input.analysis?.notes || []));
    add({id: 'rules', kind, tone: 'concept', label, detail: detail.join('\n\n')}, predicates ? '适用条件' : '计算规则');
  }

  function addEvidence(value: unknown, kind: string, provenance = '', parent = focus.id) {
    const records = new Map<string, string>();
    for (const raw of Array.isArray(value) ? value : [value]) {
      const row: AuditRow = typeof raw === 'string' ? {path: raw} : graphRecord(raw);
      const anchor = valueText(row.path || row.external_key || row.name || row.locator, '');
      const hashes = ['sha256', 'block_sha256', 'declared_sha256'].filter(key => row[key])
        .map(key => key + ' ' + valueText(row[key]));
      if (!anchor && !hashes.length) continue;
      const location = [row.kind, row.path, row.external_key, row.name, row.locator, row.revision_id, row.status]
        .map(part => valueText(part, '')).filter(Boolean);
      records.set([...location, ...hashes].join(' · '), anchor.split('/').pop() || '来源证据');
    }
    if (!records.size) return false;
    const label = records.size === 1 ? [...records.values()][0] : '口径与来源证据';
    add({id: 'evidence:' + parent, label, kind, tone: 'document',
      detail: [provenance, ...records.keys()].filter(Boolean).join('\n\n')}, '依据', parent);
    return true;
  }
  return {nodes, edges, add, addEvidence};
}

function SourceGraph({item}: {item: CandidateDetail}) {
  const {nodes, edges, addEvidence} = sourceSnapshotGraph({
    id: item.id, label: item.name, kind: '来源口径', tone: 'metric',
    detail: [sourceCaption(item), valueText(item.definition, ''), item.content_hash].filter(Boolean).join('\n'),
  }, {detail: item.detail, origin: item.origin, tables: item.tables, formula: item.formula,
    time: item.origin === 'code_metric' ? item.time : undefined, analysis: item.filter_analysis});
  addEvidence(item.evidence, '来源证据');
  return <section className="ms-graph" aria-label={item.name + '的指标依赖与证据'}><h3>指标依赖与证据</h3>
    <MetricSnapshotGraph key={item.id + '/' + item.content_hash} nodes={nodes} edges={edges} focusId={item.id}/>
  </section>;
}

export function CandidatePage({id, topic, revision, navigate, onTrial, onCatalog, refresh, notify, renderIndex}: {
  id: string; topic: string; revision: number; navigate: (hash: string) => void;
  onTrial: TrialHandler; onCatalog: (id: string) => void; refresh: () => void; notify: (text: string) => void;
  renderIndex: (item: CandidateDetail) => ReactNode;
}) {
  const [formAction, setFormAction] = useState<Decision | '' | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const result = useWorkbenchRead<CandidateDetail>(candidatePath(id), revision);
  const item = result.data;
  const heading = useRef<HTMLHeadingElement>(null);
  const focused = useRef('');
  useEffect(() => {
    if (item && focused.current !== item.id) {
      focused.current = item.id;
      heading.current?.focus();
    }
  }, [item]);
  const proof = lineageProof(item?.detail);
  const history = useWorkbenchRead<{items: AuditRow[]}>(item && historyOpen ? candidatePath(id) + '/history' : null, revision);
  // On a bookmarked source, the link belongs to the current, visible review.
  const adoption = item?.history?.find(row => row.kind === 'review' && row.action === 'adopt' && row.item_id === id
    && row.version === item.review_version && row.content_hash === item.content_hash);
  const standardId = typeof adoption?.standard_id === 'string' ? adoption.standard_id : '';
  function reread() {setFormAction(null); refresh();}
  return <div className={item ? 'mw-source-layout' : undefined}>
    {item && renderIndex(item)}
    <section aria-label="来源口径详情">
    <div className="mw-breadcrumb"><RouteLink href={governanceHash()} open={navigate}>全部指标主题</RouteLink>
      {(item?.topic_id || topic) && <><span aria-hidden="true">/</span>
        <RouteLink href={governanceHash(item?.topic_id || topic)} open={navigate}>{item?.topic_name || '返回主题'}</RouteLink></>}</div>
    <ReadState result={result} label="来源详情"/>
    {item && <>
      <header className="mw-heading"><div><h2 ref={heading} tabIndex={-1}>{item.name}</h2>
        <p>{sourceCaption(item)}</p></div><SourceStates item={item}/></header>
      {item.topic_id === 'archived' || item.intake_active === false ? <p className="mw-state">来源已归档，可查看冻结证据与审核历史。</p>
        : formAction === null ? <div className="mw-actions">
          {standardId ? <RouteLink href={standardVersionHash(standardId)} open={navigate}>查看标准版本</RouteLink>
            : item.review_status !== 'adopted' && canAdoptSource(item) &&
              <button type="button" className="mw-primary" onClick={() => setFormAction('adopt')}>采纳为标准</button>}
          <button type="button" onClick={() => setFormAction('')}>记录审核结论</button>
          {item.topic_id !== 'unidentified' && <button type="button" onClick={() => setFormAction('move')}>调整主题</button>}
          <button type="button" onClick={reread}>刷新详情</button>
        </div> : <DecisionForm item={item} initialAction={formAction} reload={reread} cancel={() => setFormAction(null)}
          onSaved={(action, receipt) => {
            if (action === 'adopt' && receipt?.action === 'adopt' && receipt.id === item.id && receipt.content_hash === item.content_hash &&
                typeof receipt.standard_id === 'string' && receipt.standard_id && Number.isSafeInteger(receipt.standard_version) &&
                Number(receipt.standard_version) > 0) {
              notify('已采纳为标准 · v' + receipt.standard_version + '。');
              navigate(standardVersionHash(receipt.standard_id));
              return;
            }
            notify(action === 'adopt' ? '采纳回执缺少匹配的标准版本，请核对来源审核历史。' : '审核结论已保存。');
            reread();
          }}
          onDenied={message => {notify(message); reread();}}/>}
      <article className="mw-surface" aria-label={item.name + '详情'}>
        <p className="mw-definition">{valueText(item.definition, '此来源未留存业务定义。')}</p>
        <MetricDetailTabs mapping={<>
        <Facts items={[
          ['选中度量', valueText(item.measure, '待识别')], ['度量表达式', <code>{valueText(item.formula, '度量待识别')}</code>],
          ['关键过滤', valueText(item.filter_summary, '过滤证据待核实')],
          ...(item.topic_reason?.trim() ? [['归组依据', item.topic_reason] as [string, string]] : []),
          ['统计粒度', valueText(item.grain)], ['业务时间', valueText(item.time)], ['单位', valueText(item.unit)],
          ['来源表', valueText(item.tables, '来源表待核实')], ['来源版本', <code>{item.content_hash}</code>],
          ['审核版本', valueText(item.review_version)],
        ]}/>
        {isMetricProof(proof) && <MetricHandoffEvidence proof={proof}/>}
        <section className="mw-divider"><h3>过滤与计入条件</h3><MetricFilterRules analysis={item.filter_analysis}/></section>
        </>} evidence={<section className="mw-divider" aria-label="原始证据"><h3>原始证据</h3>
          <Evidence value={item.evidence}/>
          {item.detail != null && <details><summary>来源详情原文</summary><pre>{valueText(item.detail)}</pre></details>}
        </section>} review={<>
          <Facts items={[['审核状态', reviewLabel(item.review_status)], ['审核版本', valueText(item.review_version)]]}/>
          <button type="button" aria-expanded={historyOpen} onClick={() => setHistoryOpen(value => !value)}>
            {historyOpen ? '收起审核历史' : '查看审核历史'}</button>
          {historyOpen && <><ReadState result={history} label="审核历史"/>{history.data && <AuditTrail items={history.data.items} navigate={navigate}/>}</>}
        </>}/>
        <section className="mw-divider"><h3>试算条件</h3>
          <TrialControl trial={item.trial} owner={item} onTrial={onTrial}/>
          {item.publication?.status === 'published' && <button type="button" onClick={() => onCatalog(item.id)}>查看已上架来源</button>}
        </section>
      </article>
      <SourceGraph item={item}/>
    </>}
  </section></div>;
}

type CompareField = [string, (item: CandidateDetail) => ReactNode];
const compareFields: CompareField[] = [
  ['出处', sourceCaption], ['选中度量', item => valueText(item.measure, '待识别')],
  ['度量表达式', item => <code>{valueText(item.formula, '度量待识别')}</code>],
  ['关键过滤', item => valueText(item.filter_summary, '过滤证据待核实')],
  ['过滤证据', item => <MetricFilterRules analysis={item.filter_analysis}/>],
  ['统计粒度', item => valueText(item.grain)], ['业务时间', item => valueText(item.time)],
  ['单位', item => valueText(item.unit)], ['来源表', item => valueText(item.tables)],
  ['当前状态', item => <SourceStates item={item}/>], ['来源版本', item => <code>{item.content_hash}</code>],
  ['原始证据', item => <Evidence value={item.evidence}/>],
];

export function Comparison({pair, close, refresh}: {pair: [Candidate, Candidate]; close: () => void; refresh: () => void}) {
  const left = useWorkbenchRead<CandidateDetail>(candidatePath(pair[0].id));
  const right = useWorkbenchRead<CandidateDetail>(candidatePath(pair[1].id));
  const both = left.data && right.data ? [left.data, right.data] : null;
  const changed = both?.some((item, index) => item.id !== pair[index].id || item.topic_id !== pair[index].topic_id ||
    item.content_hash !== pair[index].content_hash || item.review_version !== pair[index].review_version);
  return <section className="mw-surface mw-comparison" aria-label="两个来源口径逐项对照">
    <header className="mw-heading"><h3>口径对比</h3><button type="button" onClick={close}>收起对比</button></header>
    <ReadState result={left} label={pair[0].name}/><ReadState result={right} label={pair[1].name}/>
    {changed && <div className="mw-state" role="alert">所选来源或审核版本已变化。<button type="button" onClick={refresh}>重新读取候选</button></div>}
    {both && !changed && <table className="mw-matrix"><thead><tr><th scope="col">对比项</th>
      {both.map(item => <th scope="col" key={item.id}>{item.name}<small>{item.source_name}</small></th>)}</tr></thead>
      <tbody>{compareFields.map(([name, render]) => <tr key={name}><th scope="row">{name}</th>
        {both.map(item => <td key={item.id}>{render(item)}</td>)}</tr>)}</tbody></table>}
  </section>;
}
