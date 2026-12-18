import React, {useEffect, useRef, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Input, InputNumber, Modal, Select, Space, Spin, Table, Tag} from 'antd';
import {request} from './GovernanceExtensions';
import {MetricFilterRules} from './MetricFilterRules';
import type {CandidateTrialBinding} from './ecommerceTrialView';
import {firstBatchGroup, firstBatchLabels, governanceTrialMetric, lineageIssue, matchesGovernanceScope,
  priorCatalogStatus, publicationRequest, publicationView, summarizeGovernance,
  type CatalogAction, type PublicationControl} from './metricGovernanceView.ts';
import './metric-governance.css';

type Row = Record<string, any>;
const root = '/api/semantic/v1/metric-governance';
const states: Record<string, string> = {
  pending_review: '待审核', confirmed: '已确认对应口径', new_candidate: '新指标候选', catalog_published: '已上架',
  catalog_withdrawn: '已下架', conflict: '口径冲突', requires_modeling: '需建模', rejected: '已退回',
};
const decisions = {
  confirm_existing: '确认对应已有口径', new_candidate: '登记为新候选',
  conflict: '标记口径冲突', requires_modeling: '转入建模', reject: '退回',
};
const decisionHelp: Record<string, string> = {
  confirm_existing: '这份定义与已有指标一致，登记为对应已有口径。',
  new_candidate: '这份定义有独立用途。保存为候选后，可直接上架到指标目录。',
  conflict: '同一业务指标的金额、日期、筛选或粒度有差异，留待核对。',
  requires_modeling: '需要补齐数据表、字段或业务映射。保存后可在队列范围中筛选「需建模」。',
  reject: '证据不足或不适合纳入治理，保留退回理由。',
};
const options = (map: Record<string, string>) => Object.entries(map).map(([value, label]) => ({value, label}));
const repr = (value: any) => typeof value === 'string' ? value : JSON.stringify(value, null, 2);
const errorMessage = (error: unknown) => error instanceof Error ? error.message : String(error);

function category(row: Row) {
  if (row.origin === 'code_metric') return '代码指标';
  return row.lineage.classification === 'measure' ? '看板指标' : '待识别报表';
}

function evidenceKind(kind: string) {
  return ({warehouse_sql: '数仓 SQL', metabase_card_definition: 'Metabase 指标定义',
    metabase_dashboard_usage: '看板使用记录', glossary: '指标词典', scenario_definition: '场景定义'} as Record<string, string>)[kind] || kind;
}

function PublicationForm({control, disabled, loading, onSubmit}: {
  control: PublicationControl; disabled: boolean; loading: boolean; onSubmit: (action: CatalogAction, reason: string) => void;
}) {
  const [reason, setReason] = useState(control.initialReason);
  const fieldId = 'governance-reason-' + control.action;
  return <div className="governance-publication-form">
    <label htmlFor={fieldId}>{control.reasonLabel}</label>
    <Input.TextArea id={fieldId} value={reason} maxLength={2000} autoSize={{minRows:1,maxRows:5}}
      disabled={disabled} onChange={event => setReason(event.target.value)}/>
    <Button aria-label={control.button} type={control.action === 'publish' ? 'primary' : 'default'} danger={control.action === 'withdraw'}
      disabled={disabled || !reason.trim()} loading={loading} onClick={() => onSubmit(control.action, reason)}>{control.button}</Button>
  </div>;
}

function CatalogPublication({item, canReview, disabled, busy, onChange, onOpen, onRefresh}: {
  item: Row; canReview: boolean; disabled: boolean; busy: string;
  onChange: (action: CatalogAction, reason: string) => void; onOpen: () => void; onRefresh: () => void;
}) {
  const view = publicationView(item);
  return <section className="governance-publication" aria-label="指标目录上架管理">
    <div className="governance-publication-heading">
      <h3>目录状态 {view && <Tag color={view.status === 'published' ? 'green' : 'default'}>{view.label}</Tag>}</h3>
      <Space wrap>
        {view?.status === 'published' && <Button disabled={disabled} onClick={onOpen}>查看已上架指标</Button>}
        <Button aria-label="刷新详情" disabled={disabled} loading={busy === 'refresh'} onClick={onRefresh}>刷新详情</Button>
      </Space>
    </div>
    {item.intake_active === false && <p>该项已移出本轮采集范围。审核或上架前，请先重新纳入采集。</p>}
    {!view ? <Alert type="warning" showIcon title="目录状态暂未核实，请刷新详情。"/> : <>
      {item.intake_active !== false && view.note && <p>{view.note}</p>}
      {canReview && view.controls.map(control => <PublicationForm key={control.action} control={control}
        disabled={disabled || !item.content_hash} loading={busy === control.action} onSubmit={onChange}/>)}
      <h4>上下架历史</h4>
      {view.history.length === 0 ? <p className="muted">暂无上下架记录</p>
        : <ol className="governance-publication-history" aria-label="上下架历史">
          {view.history.map(event => <li key={event.version}>
            <div><strong>{event.action === 'publish' ? '上架' : '下架'}</strong><span>版本 {event.version}</span>
              <span>{event.actor}</span><time dateTime={new Date(event.at * 1000).toISOString()}>
                {new Date(event.at * 1000).toLocaleString('zh-CN', {hour12:false})}</time></div>
            <p>{event.reason || '未记录理由'}</p>
          </li>)}
        </ol>}
    </>}
  </section>;
}

export function MetricGovernancePanel({role,initialScope,onOpenMetric,onOpenTrial}: {
  role:string; initialScope:'all'|'first_batch'; onOpenMetric:(id:string)=>void; onOpenTrial:(id:'ec_gmv',binding:CandidateTrialBinding)=>void;
}) {
  const [rows, setRows] = useState<Row[]>([]);
  const [sources, setSources] = useState<Row[]>([]);
  const [source, setSource] = useState('');
  const [days, setDays] = useState<number | null>(90);
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState('');
  const [state, setState] = useState('');
  const [scope, setScope] = useState<string>(initialScope);
  const [snapshot, setDetail] = useState<Row | null>(null);
  const [decision, setDecision] = useState('');
  const [reason, setReason] = useState('');
  const [run, setRun] = useState<Row | null>(null);
  const [receipt, setReceipt] = useState<Row | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [loading, setLoading] = useState(true);
  const [loaded,setLoaded] = useState(false);
  const [sql, setSql] = useState('');
  const displayed = useRef<Row | null>(null);
  const actionInFlight = useRef(false);
  const queueRead = useRef(0);

  const selected = sources.find(item => item.id === source);
  const runId = run?.id;
  const polling = run?.state === 'queued' || run?.state === 'running';
  const disabled = !!busy || polling;
  const canReview = role === 'admin' || role === 'reviewer';
  const listed = snapshot && rows.find(row => row.id === snapshot.id);
  const detail = snapshot && listed?.intake_active === false ? {...snapshot, intake_active:false} : snapshot;
  const trialMetric = detail && governanceTrialMetric(detail);
  const evidenceFacts: Row[] = detail?.lineage.metric_evidence?.filter((fact:Row) => fact.key !== 'filters') ?? [];

  async function loadQueue(): Promise<Row[]> {
    const read = ++queueRead.current;
    try {
      const {items} = await request(root + '?compact=true&include_catalog_history=true');
      if (read === queueRead.current) {setRows(items); setLoaded(true)}
      return items;
    } catch (error) {
      if (read === queueRead.current) {setRows([]); setLoaded(false)}
      throw error;
    }
  }

  async function load(showLoading = false) {
    if (showLoading) setLoading(true);
    try {
      const [, available] = await Promise.all([loadQueue(), request('/api/ingestion/sources')]);
      const active = available.items.filter((item: Row) => item.provider === 'metabase' && item.enabled);
      setSources(active);
      setSource(previous => active.find((item: Row) => item.id === previous)?.id
        || active.find((item: Row) => item.config?.dashboard_discovery)?.id
        || active[0]?.id || '');
    } finally {
      if (showLoading) setLoading(false);
    }
  }

  useEffect(() => { load(true).catch(e => setError(e.message)); }, []);

  useEffect(() => {
    if (!runId || !polling) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const latest = await request('/api/ingestion/runs/' + runId);
        if (cancelled) return;
        setRun(latest);
        if (['queued', 'running'].includes(latest.state)) timer = setTimeout(poll, 1500);
        else await load();
      } catch (e: any) {
        if (!cancelled) { setError(e.message); setRun(null); }
      }
    }
    timer = setTimeout(poll, 1000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [runId, polling]);

  async function act(name: string, fn: () => Promise<void>) {
    if (actionInFlight.current) return;
    actionInFlight.current = true;
    setBusy(name);
    setError('');
    try { await fn(); } catch (e: any) { setError(e.message); }
    finally { actionInFlight.current = false; setBusy(''); }
  }

  async function scan() {
    if (!selected || !days) return;
    if (!selected.config.dashboard_discovery) {
      await request('/api/ingestion/sources/' + source + '/config', 'PATCH', {
        config: {...selected.config, dashboard_discovery: true, recent_days: days},
      });
    }
    setReceipt(null);
    setRun(await request('/api/ingestion/sources/' + source + '/scan', 'POST', {
      idempotency_key: crypto.randomUUID(),
    }));
  }

  async function intake(codeOnly: boolean) {
    setReceipt(await request(root + '/import', 'POST', {
      include_code_metrics: true, include_recent_cards: !codeOnly,
      source_id: codeOnly ? null : source, recent_days: days,
      idempotency_key: crypto.randomUUID(),
    }));
    await load();
  }

  const summary = summarizeGovernance(rows);
  const searchText = search.trim().toLowerCase();
  const filtered = rows.filter(row => {
    const scopeMatches = matchesGovernanceScope(row,scope);
    const matchesSearch = !searchText || [row.name, row.metric_id, ...(row.lineage.tables || []),
      ...(row.lineage.dashboard_refs || []).map((item: Row) => item.dashboard_name)]
      .some(value => String(value || '').toLowerCase().includes(searchText));
    return scopeMatches && matchesSearch && (!kind || kind === category(row)) && (!state || row.state === state);
  }).sort((left, right) => {
    const order = ['gmv', 'valid_orders', 'refund'];
    const leftGroup = order.indexOf(firstBatchGroup(left) || '');
    const rightGroup = order.indexOf(firstBatchGroup(right) || '');
    return (leftGroup < 0 ? order.length : leftGroup) - (rightGroup < 0 ? order.length : rightGroup)
      || String(left.name).localeCompare(String(right.name), 'zh-CN');
  });

  function showDetail(full: Row | null) {
    displayed.current = full;
    setDetail(full);
    setDecision('');
    setReason('');
    setSql('');
  }

  async function readDetail(id: string): Promise<Row> {
    const item = await request(root + '/' + encodeURIComponent(id));
    if (item?.id !== id) throw new Error('返回的治理项与当前选择不符。');
    return item;
  }

  async function openDetail(row: Row) {
    try {
      showDetail(await readDetail(row.id));
    } catch (error) {
      try { await loadQueue(); }
      catch (queueError) { throw new Error(`${errorMessage(error)} 队列刷新失败（${errorMessage(queueError)}）`); }
      throw error;
    }
  }

  async function refreshDetail(item: Row, operationError = '') {
    const [current, queue] = await Promise.allSettled([readDetail(item.id), loadQueue()]);
    const issues = [];
    if (current.status === 'rejected') issues.push('详情刷新失败（' + errorMessage(current.reason) + '）');
    if (queue.status === 'rejected') issues.push('队列刷新失败（' + errorMessage(queue.reason) + '）');
    const row = queue.status === 'fulfilled' && queue.value.find(row => row.id === item.id);
    if (row && current.status === 'fulfilled' && (row.state !== current.value.state
        || (row.content_hash && row.content_hash !== current.value.content_hash)
        || (row.publication && row.publication.version !== current.value.publication?.version))) {
      issues.push('读取期间治理项再次变化，请从队列重新打开。');
    }
    if (displayed.current === snapshot) showDetail(current.status === 'fulfilled' && !issues.length ? current.value : null);
    if (operationError && !issues.length) issues.push('已刷新详情及审核队列，请按当前状态核对。');
    if (operationError) issues.unshift(operationError);
    if (issues.length) throw new Error(issues.join(' '));
  }

  async function changeDetail(action: CatalogAction | 'decision', body: Row) {
    if (!canReview || !detail || displayed.current !== snapshot || (detail.intake_active === false && action !== 'withdraw')) return;
    let operationError = '';
    try { await request(root + '/' + encodeURIComponent(detail.id) + '/' + action, 'POST', body); }
    catch (error) { operationError = errorMessage(error); }
    // Read the current authorized history even when the POST response was lost.
    await refreshDetail(detail, operationError);
  }

  async function saveDecision() {
    if (detail?.state !== 'pending_review' || !decision || !reason.trim()) return;
    await changeDetail('decision', {decision, reason: reason.trim(), expected_hash: detail.content_hash});
  }

  function changePublication(action: CatalogAction, reason: string) {
    if (!detail || disabled) return;
    const body = publicationRequest(detail, action, reason);
    if (body) void act(action, () => changeDetail(action, body));
  }

  const summaryItems = [
    ['首批业务定义', Object.values(summary.firstBatch).reduce((total, count) => total + count, 0) + ' 条', 'first_batch'],
    ['全量待审核', summary.pending + ' 条', 'pending'],
    ['口径冲突', summary.conflicts + ' 条', 'conflict'],
    ['全量血缘问题', summary.lineageGaps + ' 条', 'lineage'],
  ];

  return <div className="metric-governance">
    <div className="page-heading">
      <div><div className="eyebrow">METRIC GOVERNANCE</div><h1>指标治理</h1>
        <p>{scope === 'first_batch' ? '首批包含 GMV、有效订单量和退款金额。' : ''}按来源审核指标定义，查看各版本的上架记录。</p></div>
    </div>

    <div className="governance-summary" aria-label="指标治理概览">
      {summaryItems.map(([label, value, target]) => <button key={label} className={scope === target ? 'selected' : ''}
        disabled={loading || !loaded} aria-pressed={scope === target} onClick={() => {setScope(target);setKind('');setState('');setSearch('')}}><span>{label}</span><b>{!loaded ? '—' : value}</b></button>)}
    </div>
    <p className="muted governance-scope-note">首批业务定义按 GMV、有效订单量、退款金额归组，包含各自来源定义；待审核、冲突和血缘问题按全量范围统计，问题项可能同时属于多个类别。</p>

    <details className="metric-source-tools">
      <summary>来源与更新{selected ? ' · ' + selected.name : ''}</summary>
      <Card size="small" title="导入指标定义">
        <Space wrap>
          <Select aria-label="Metabase 来源" placeholder="选择 Metabase 来源" style={{minWidth:245}}
            value={source || undefined} disabled={disabled || loading}
            options={sources.map(item => ({label:item.name, value:item.id}))}
            onChange={value => { setSource(value); setRun(null); setReceipt(null); }}/>
          <label>最近 <InputNumber aria-label="最近使用天数" min={1} max={3650} precision={0} value={days}
            onChange={value => { setDays(value); setReceipt(null); }} disabled={disabled}/></label>
          <span>天</span>
          {role === 'admin' && <Button disabled={disabled || !selected || !days} loading={polling}
            onClick={() => act('scan', scan)}>扫描全部看板</Button>}
          <Button type="primary" disabled={disabled || !selected?.last_run || !!selected?.error || !days}
            loading={busy === 'import'} onClick={() => act('import', () => intake(false))}>导入代码与近期看板指标</Button>
          <Button disabled={disabled || !days} onClick={() => act('code', () => intake(true))}>仅导入代码指标</Button>
        </Space>
        <p className="muted">按卡片最近使用或所属看板最近浏览筛选。同名定义分别保留，明细报表进入待识别列表。</p>
        {sources.length === 0 && <Alert style={{marginTop:12}} type="warning" title="尚未配置可用的 Metabase 来源"/>}
        {run && <Alert style={{marginTop:12}} type={run.state === 'failed' ? 'error' : run.state === 'succeeded' ? 'success' : 'info'}
          title={run.error || (run.state === 'succeeded' ? '扫描完成，可以导入' : polling ? '正在扫描看板与卡片' : '扫描已结束')}/>}
        {receipt && <Alert style={{marginTop:12}} type="success"
          title={`本次导入 · 代码 ${receipt.code_metrics} 项，看板指标 ${receipt.metabase_measures} 项，待识别报表 ${receipt.reports_to_identify} 张`}
          description={`看板 ${receipt.dashboards_scanned} 个，卡片 ${receipt.metabase_cards_scanned} 张，近期 ${receipt.metabase_cards} 张，过期 ${receipt.stale_usage_excluded} 张，时间未知 ${receipt.unknown_usage_excluded} 张。归属读取受限 ${receipt.membership_denied} 张。新增 ${receipt.new_items} 项，更新 ${receipt.updated_items} 项。`}/ >}
      </Card>
    </details>

    {error && !detail && <Alert type="error" title={error} closable onClose={() => setError('')}/>}

    <Card className="metric-governance-list" title={loaded?`审核队列 · ${filtered.length} 条`:'审核队列'} style={{marginTop:16}}>
      <Space wrap className="governance-filters">
        <Input.Search placeholder="搜索指标、表或看板" value={search} allowClear onChange={event => setSearch(event.target.value)}/>
        <Select aria-label="队列范围" style={{width:145}} value={scope}
          options={[{value:'first_batch',label:'首批指标'}, {value:'pending',label:'待审核'}, {value:'new_candidate',label:'新指标候选'},
            {value:'requires_modeling',label:'需建模'}, {value:'conflict',label:'口径冲突'}, {value:'lineage',label:'血缘问题'}, {value:'attention',label:'冲突与缺口'}, {value:'all',label:'全部治理项'}]}
          onChange={setScope}/>
        <Select aria-label="治理类型" style={{width:145}} value={kind}
          options={['','代码指标','看板指标','待识别报表'].map(value => ({value, label:value || '全部类型'}))}
          onChange={setKind}/>
        <Select aria-label="审核状态" style={{width:160}} value={state}
          options={[{value:'',label:'全部审核状态'}, ...options(states)]} onChange={setState}/>
      </Space>
      {searchText && <p className="muted">在当前筛选范围内搜索，匹配 {filtered.length} 条。</p>}
      {loading ? <div className="governance-loading"><Spin/><span>正在加载治理结果</span></div>
        : !loaded ? <Button onClick={()=>act('retry',()=>load(true))}>重新加载治理队列</Button> : <Table<Row> rowKey="id" size="small" dataSource={filtered} pagination={{defaultPageSize:20, showSizeChanger:true, pageSizeOptions:[20,50,100], showTotal:total => `共 ${total} 条`}}
          scroll={{x:850}} locale={{emptyText:<Empty description={scope === 'first_batch' ? '首批指标暂无候选，可搜索全部治理项' : '没有符合条件的治理项'}/>}}
          columns={[
            {title:'业务指标',width:130,render:(_, row) => {const group = firstBatchGroup(row);return group ? <Tag color="blue">{firstBatchLabels[group]}</Tag> : category(row);}},
            {title:'来源定义',dataIndex:'name',render:(name, row) => <Button type="link" disabled={!!busy} style={{whiteSpace:'normal',height:'auto',textAlign:'left',padding:0}}
              onClick={() => act('open', () => openDetail(row))}>{name}</Button>},
            {title:'来源表',render:(_, row) => row.lineage.tables?.join('、') || '待核实',ellipsis:true},
            {title:'需要关注',render:(_, row) => {const issue = lineageIssue(row);return issue ? <Tag color="orange">{issue}</Tag> : row.state === 'conflict' ? <Tag color="red">口径冲突</Tag> : '—';}},
            {title:'审核状态',dataIndex:'state',render:(value, row) => {const prior = priorCatalogStatus(row); return <Space size={4} wrap>
              <Tag color={value === 'pending_review' ? 'gold' : value === 'conflict' ? 'red' : value === 'catalog_published' ? 'green' : 'blue'}>{states[value] || value}</Tag>
              {prior && <Tag>{prior}</Tag>}{row.intake_active === false && <Tag>已移出采集范围</Tag>}</Space>}},
          ]}/>}
    </Card>

    <Modal className="governance-detail-modal" title={detail?.name} width={960} open={!!detail} onCancel={() => {showDetail(null);setError('')}} footer={null}
      styles={{body:{maxHeight:'75vh',overflowY:'auto'}}} destroyOnHidden>
      {detail && <>
        {error && <Alert style={{marginBottom:16}} type="error" title={error} closable onClose={() => setError('')}/>}
        {lineageIssue(detail) && <Alert style={{marginBottom:16}} type="warning" showIcon title={lineageIssue(detail)}
          description="这是当前来源能证明的范围。缺少的关系或表映射需要人工补证，不能按名称推断。"/>}
        {detail.state === 'conflict' && <Alert style={{marginBottom:16}} type="error" showIcon title="该定义已标记为口径冲突"
          description={detail.review_reason || '请对照来源定义与已确认口径后处理。'}/>}
        <Descriptions className="metric-rule-details" column={1} bordered size="small" items={[
          ['审核状态',states[detail.state]],['业务口径',detail.definition],['指标标识',detail.metric_id],['来源表',detail.lineage.tables?.join('、')||'待核实'],
          ['度量表达式',repr(detail.lineage.formula)||[detail.lineage.aggregation,detail.lineage.measure].filter(Boolean).join(' · ')],
          ['过滤规则',<MetricFilterRules analysis={detail.filter_analysis} legacyFilters={detail.lineage.filters ?? detail.filters}/>],
          ['时间字段',detail.lineage.event_time],['粒度',detail.lineage.grain],['单位',detail.lineage.unit],
          ['所属看板',detail.lineage.dashboard_refs?.map((item:Row)=>item.dashboard_name).join('、')],['最近使用',detail.usage.last_used_at],
          ['最近看板浏览',detail.usage.last_viewed_at],['审核理由',detail.review_reason],
        ].filter(([, value]) => value).map(([label, value]) => ({key:String(label),label:String(label),children:value}))}/>

        {evidenceFacts.length > 0 && <>
          <h3>指标证据解析</h3>
          <p className="muted">从来源查询定义静态提取，用于对照判断；不执行 SQL。未知项需要查看原文或补充证据。</p>
          <Descriptions column={1} bordered size="small" items={evidenceFacts.map((fact:Row) => ({
            key:fact.key, label:fact.label, children:<Space wrap>
              <span>{fact.value}</span>
              <Tag color={fact.status === 'found' ? 'green' : fact.status === 'not_found' ? 'default' : 'orange'}>
                {fact.status === 'found' ? '已从证据提取' : fact.status === 'not_found' ? '证据中未发现' : '待核实'}
              </Tag>
            </Space>,
          }))}/>
        </>}

        {trialMetric && canReview && <Button className="governance-trial" disabled={disabled}
          onClick={() => onOpenTrial(trialMetric,{id:detail.id,content_hash:detail.content_hash})}>打开 GMV 受控试算</Button>}

        {canReview && detail.intake_active !== false && detail.state === 'pending_review' && <div className="governance-review-form">
          <h3>审核结论</h3>
          <Space wrap>
            <Select aria-label="审核决定" placeholder="选择审核结论" style={{minWidth:190}}
              value={decision || undefined} disabled={disabled} onChange={setDecision} options={options(decisions)}/>
            <Input aria-label="判断依据" placeholder="说明判断依据" value={reason}
              onChange={event => setReason(event.target.value)} disabled={disabled} maxLength={2000}/>
            <Button type="primary" disabled={!decision || !reason.trim() || disabled}
              onClick={() => act('review', saveDecision)}>保存审核决定</Button>
          </Space>
          {decision && <p className="muted">{decisionHelp[decision]}</p>}
        </div>}

        <CatalogPublication key={[detail.id, detail.content_hash, detail.state, detail.publication?.version, detail.intake_active !== false].join('/')}
          item={detail} canReview={canReview} disabled={disabled} busy={busy} onChange={changePublication}
          onOpen={() => onOpenMetric(detail.id)} onRefresh={() => act('refresh', () => refreshDetail(detail))}/>

        <h3>来源证据 · {detail.evidence.length} 项</h3>
        <div className="governance-evidence-list">
          {detail.evidence.map((item:Row, index:number) => <div className="governance-evidence" key={index}>
            <div className="governance-evidence-heading"><b>{evidenceKind(item.kind)}</b><span>{item.path || item.external_key || '来源文件'}</span></div>
            <p className="governance-evidence-locator">定位：{item.locator || 'SQL 文件'} · SHA-256：{item.sha256 || '原件待补'}</p>
            {item.revision_id && <p className="governance-evidence-locator">来源版本：{item.revision_id}</p>}
            {item.quote && <details><summary>查看原文片段</summary><pre className="fine-definition">{repr(item.quote?.native?.query || item.quote)}</pre></details>}
            {item.kind === 'warehouse_sql' && item.sha256 && <Button disabled={disabled} onClick={() => act('sql', async () => {
              const result = await request(root + '/' + detail.id + '/sql/' + index);
              if (displayed.current === snapshot) setSql(result.sql);
            })}>查看加工 SQL</Button>}
          </div>)}
        </div>
        {(detail.lineage.source_cards || []).map((card:Row) => <details className="governance-evidence" key={card.id}>
          <summary>上游保存的问题 · {card.name}（#{card.id}）</summary>
          <code>{card.sha256}</code><pre className="fine-definition">{repr(card.dataset_query)}</pre>
        </details>)}
        {sql && <pre className="fine-definition">{sql}</pre>}
      </>}
    </Modal>
  </div>;
}
