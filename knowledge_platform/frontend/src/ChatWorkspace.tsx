import React,{useEffect,useRef} from 'react';
import {Alert,Button,Input,Space,Spin,Table} from 'antd';
import {
 ArrowRightOutlined, ArrowUpOutlined, BookOutlined, CodeOutlined, CommentOutlined,
 ReloadOutlined, RightOutlined,
 TableOutlined,
} from '@ant-design/icons';
import {chatResultRows,chatFactSummary} from './chatWorkflow';
import type {ChatMessage as Message} from './chatWorkflow';
import {useBusinessChat} from './BusinessChatProvider';
import './chat-workspace.css';
type Json=Record<string,any>;
const businessMode = {
  title: '问业务',
  heading: '有什么想了解的？',
  intro: '查指标口径、按日期查数，或把口径整理成 SQL。',
  placeholder: '问口径、查指标或生成 SQL…',
  icon: CommentOutlined,
  examples: [
   {label: '指标口径', text: 'GMV怎么计算？', icon: BookOutlined},
   {label: '按日期查数', text: '2026-11-10 的 GMV 是多少，快照 2026-11-11', icon: TableOutlined},
   {label: '生成 SQL', text: '生成电商 GMV 的 SQL', icon: CodeOutlined},
  ],
};
const statuses:Json={answered:'已有依据',needs_query:'待查询',needs_evidence:'待补证据',not_found:'暂无依据',reuse:'可复用',development_required:'需建设数据链路',needs_confirmation:'待确认口径',unsupported:'暂不支持'};
const missing:Json={start:'业务开始日期',end:'业务结束日期',partition:'快照分区',confirmed_metric:'已确认指标',net_metric_contract:'净成交额口径',category_mapping:'类目映射',unsupported_conditions:'当前查询计划无法表示的筛选条件',valid_date:'有效日期'};
const runStates:Json={queued:'排队中',running:'查询中',succeeded:'查询完成',failed:'查询失败',outcome_unknown:'执行状态待核查',interrupted:'已中断',cancelled:'已取消'};
function Disclosure({label,children}:{label:string,children:React.ReactNode}) {
 return <details className="chat-disclosure">
  <summary><RightOutlined aria-hidden="true"/><span>{label}</span></summary>
  <div className="chat-disclosure-body">{children}</div>
 </details>;
}

function SqlBlock({sql,label='SQL'}:{sql:string,label?:string}) {
 return <pre className="chat-sql-code" aria-label={label} tabIndex={0}><code>{sql}</code></pre>;
}

function Evidence({refs=[]}:{refs?:Json[]}) {
 return <div className="chat-evidence-list">{refs.map((ref,i)=>{
  const excerpt=ref.quote||ref.excerpt;
  return <div className="chat-evidence" key={i}>
   <strong>{ref.id||'证据 '+(i+1)}</strong>
   <p>{[ref.path||ref.source_name||ref.source_id,ref.locator||'来源修订'].filter(Boolean).join(' · ')}</p>
   {excerpt&&<blockquote>{typeof excerpt==='string'?excerpt:JSON.stringify(excerpt,null,2)}</blockquote>}
   {(ref.sha256||ref.block_sha256)&&<small className="chat-meta">{ref.sha256||ref.block_sha256}</small>}
  </div>;
 })}</div>;
}

function Fact({value:f}:{value:Json}) {
 const confirmed=f.maturity==='confirmed';
 return <div className="chat-fact">
  <div className="chat-fact-heading">
   <span className={confirmed?'chat-fact-state chat-fact-confirmed':'chat-fact-state'}>{confirmed?'已确认':'参考，待核实'}</span>
   {f.citation_ids?.length>0&&<span className="chat-meta">{f.citation_ids.join('、')}</span>}
  </div>
  <p>{chatFactSummary(f.text)}</p>
  {f.text.includes('：{')&&<Disclosure label="原始事实"><SqlBlock sql={f.text} label="原始事实"/></Disclosure>}
 </div>;
}

function RefundAssessment({assessment}:{assessment:Json}) {
 return <section className="chat-refund-assessment" role="status" aria-label="退款口径核验">
  <div className="chat-section-heading">
   <h3>退款口径核验</h3>
   <span className="chat-state chat-state-warning">{assessment.status==='scope_mismatch'?'来源时间口径不同':'成功时间证据缺失'}</span>
  </div>
  <p>{assessment.summary}</p>
  <div className="chat-refund-sources">{assessment.sources?.map((source:Json)=><div className="chat-refund-source" key={source.id}>
   <div className="chat-refund-source-heading">
    <strong>{source.label}</strong>
    <span className={source.selected?'chat-state chat-state-positive':'chat-state'}>
     {source.selected?'已选业务范围':source.state==='not_imported'?'未导入证据':source.selected===false?'对照来源':'来源状态待核验'}
    </span>
   </div>
   <p>{[
    source.table&&`表 ${source.table}`,source.measure&&`金额字段 ${source.measure}`,
    source.grain&&`粒度 ${source.grain}`,source.known_time_field&&`现有时间字段 ${source.known_time_field}`,
    source.time_anchor&&`查询时间锚点 ${source.time_anchor}`,source.tables?.length&&`来源表 ${source.tables.join('、')}`,
   ].filter(Boolean).join(' · ')||source.reason}</p>
   {source.reason&&<small>{source.reason}</small>}
   {source.limitations?.map((limitation:string,i:number)=><small key={'limit-'+i}>{limitation}</small>)}
   {source.evidence?.map((ref:Json,i:number)=><small key={i}>
    证据：{ref.path||ref.external_key} · {ref.locator||'来源修订'}{ref.sha256?' · SHA-256 '+ref.sha256:''}
   </small>)}
  </div>)}</div>
  <ul>{assessment.issues?.map((issue:string)=><li key={issue}>{issue}</li>)}</ul>
  <p><strong>下一步证据：</strong>{assessment.next_evidence?.join('；')}</p>
  <small className="chat-meta">本轮未执行数仓查询。退款日查询保持阻断。</small>
 </section>;
}

function SqlDraft({response}:{response:Json}) {
 const draft=response.sql_preview;
 const title=draft.queries.length?(draft.parameterized?'SQL 模板 · 待补日期':'SQL 预览 · 未执行'):'暂不能生成 SQL';
 return <section className="chat-sql-draft">
  <div className="chat-section-heading"><CodeOutlined aria-hidden="true"/><h3>{title}</h3></div>
  <p>{response.answer}</p>
  {draft.queries.map((q:Json)=><div className="chat-plan-metric" key={q.metric_id}>
   <p className="chat-meta">指标 <code>{q.metric_id}</code> · 来源 <code>{q.spec?.table}</code> · 单位 {q.spec?.unit}</p>
   <SqlBlock sql={q.sql} label={q.metric_id+' SQL'}/>
   {q.integrity_sql&&<Disclosure label="粒度校验 SQL"><SqlBlock sql={q.integrity_sql} label="粒度校验 SQL"/></Disclosure>}
  </div>)}
  {draft.parameterized&&<p className="chat-meta">例如：业务日期 2026-11-10，快照 2026-11-11。</p>}
  <Disclosure label={`查看依据 · ${response.citations?.length||0} 项引用`}>
   <Evidence refs={response.citations}/>
   <p className="chat-meta">语义版本 {response.release_id} · 未执行数仓查询</p>
  </Disclosure>
 </section>;
}

function QueryPlan({plan,executionStarted,canRun,busy,loading,onExecute,onDismiss}:{
 plan:Json,executionStarted?:boolean,canRun:boolean,busy:boolean,loading:boolean,onExecute:()=>void,onDismiss:()=>void,
}) {
 return <section className="chat-query-plan">
  <div className="chat-section-heading">
   <TableOutlined aria-hidden="true"/>
   <h3>查询范围与口径</h3>
   {!executionStarted&&<span className="chat-state">待批准</span>}
  </div>
  <dl className="chat-plan-dates">
   <div><dt>业务日期</dt><dd>{plan.request.start===plan.request.end?plan.request.start:`${plan.request.start} 至 ${plan.request.end}`}</dd></div>
   <div><dt>快照分区</dt><dd>{plan.request.partition}</dd></div>
  </dl>
  {plan.queries.map((q:Json)=><div className="chat-plan-metric" key={q.metric_id}>
   <p className="chat-meta">指标 <code>{q.metric_id}</code> · 来源 <code>{q.spec.table}</code> · 单位 {q.spec.unit}</p>
   <p>按 <code>{q.spec.event_time}</code> 归日，<code>{q.spec.aggregation}({q.spec.measure||q.spec.unique_by?.join(', ')})</code>。NULL 保留。</p>
   <p>过滤：{q.spec.filters.map((v:Json)=>`${v.column||v.field} ${{ne:'不等于',eq:'等于',in:'属于'}[v.op as 'ne'|'eq'|'in']||v.op} ${JSON.stringify(v.value)}`).join('；')||'无额外过滤'}</p>
   <SqlBlock sql={q.sql} label={q.metric_id+' 拟执行 SQL'}/>
   {q.integrity_sql&&<Disclosure label="同时执行的粒度校验 SQL"><SqlBlock sql={q.integrity_sql} label="粒度校验 SQL"/></Disclosure>}
  </div>)}
  <div className="chat-plan-actions">
   <Space wrap>
    <Button type="primary" disabled={busy||!canRun||executionStarted} loading={loading} onClick={onExecute}>确认并执行只读查询</Button>
    {!executionStarted&&<Button disabled={busy} onClick={onDismiss}>暂不执行</Button>}
   </Space>
   {!canRun&&<p className="chat-meta">当前账号可预览，执行需要审核人权限。</p>}
  </div>
 </section>;
}

function QueryReceipt({run,busy,loading,onRefresh}:{run:Json,busy:boolean,loading:boolean,onRefresh:()=>void}) {
 return <section className="chat-query-result" aria-label="查询回执">
  <div className="chat-section-heading chat-receipt-heading">
   <h3>{runStates[run.state]||run.state}</h3>
   <Button icon={<ReloadOutlined/>} size="small" disabled={busy} loading={loading} onClick={onRefresh}>刷新查询回执</Button>
  </div>
  <p className="chat-meta chat-run-meta">运行 <code>{run.id}</code> · {run.finished?`耗时 ${Math.max(0,run.finished-run.created).toFixed(2)} 秒（含排队）`:'尚未完成'}</p>
  {run.error&&<Alert type="error" showIcon title={run.error}/>}
  {run.result&&<div className="chat-result-table">
   <Table<Json> rowKey={(_,i)=>String(i)} size="small" dataSource={chatResultRows(run.result.rows)} pagination={{pageSize:10}} scroll={{x:true}} columns={[
    {title:'业务日期',dataIndex:'business_date'},
    ...run.plan.request.dimension_ids.map((id:string)=>({title:id,dataIndex:id})),
    ...run.plan.queries.map((q:Json)=>({title:q.metric_id+'（'+q.spec.unit+'）',dataIndex:q.metric_id,render:(v:any)=>v===null?'NULL':String(v)})),
   ]}/>
   {!run.result.rows.length&&<p className="chat-meta">本次查询没有数据，未补零。</p>}
  </div>}
  <Disclosure label="完整执行回执、实际 SQL 与口径">
   <SqlBlock sql={JSON.stringify(run,null,2)} label="完整执行回执"/>
  </Disclosure>
 </section>;
}

export function ChatWorkspace({role,onDemo}:{role:string;onDemo?:(id:string)=>void}) {
 const {workspace,state} = useBusinessChat();
 const {selected} = state;
 const interrupted = state.open.find(row=>row.conversation_id === selected)?.interrupted_request_id;
 const thread = workspace.current();
 const config = businessMode, canRun = ['admin','reviewer'].includes(role);
 const tail = useRef<HTMLDivElement>(null), composing = useRef(false);
 const input = useRef<React.ComponentRef<typeof Input.TextArea>>(null);
 const historyReady = state.ready && (!selected || thread.history === 'ready');
 const items = historyReady ? thread.messages : [];
 const busy = thread.busy || (selected && workspace.isBusy(selected) ? 'remote' : '');
 const composerDisabled = !historyReady || !!busy || state.changingSelection;
 const last = items.at(-1);
 useEffect(()=>{
   if (last && tail.current?.getClientRects().length) tail.current.scrollIntoView({
     behavior:window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block:'end',
   });
 },[selected,items.length,last?.id,last?.response?.id,last?.error]);
 useEffect(()=>{composing.current=false;},[selected]);

 function useExample(text:string) {
   workspace.setDraft(text);
   input.current?.focus();
 }
 function result(item:Message) {
  const r=item.response;
  if(!r || !selected)return null;
  if(r.sql_preview)return <SqlDraft response={r}/>;

  const suggestion=item.harness&&!state.harness?null:r.query_suggestion;
  const facts:Json[]=r.facts||[],primary=facts.filter(f=>f.maturity==='confirmed');
  const visible=primary.length?primary:facts.slice(0,1),related=facts.filter(f=>!visible.includes(f));
  return <>
   {(statuses[r.status]||r.status)&&<span className={`chat-state ${r.status==='answered'?'chat-state-positive':r.status==='needs_evidence'?'chat-state-warning':''}`}>{statuses[r.status]||r.status}</span>}
   {r.refund_assessment&&<RefundAssessment assessment={r.refund_assessment}/>}
   <div className="chat-answer-text">{facts.length?visible.map(f=><Fact key={f.id} value={f}/>):r.answer}</div>
   {!!related.length&&<Disclosure label={`相关业务知识 · ${related.length} 项`}>{related.map(f=><Fact key={f.id} value={f}/>)}</Disclosure>}
   <Disclosure label={`查看依据 · ${r.citations?.length||0} 项引用`}>
    <Evidence refs={r.citations}/>
    <p className="chat-meta">语义版本 {r.release_id} · 本次回答没有执行查询</p>
   </Disclosure>
   {suggestion&&<div className="chat-query-step">
    {suggestion.status==='ready'?<>
     <p>日期与指标已明确，可以先预览查询。</p>
     {!item.executionStarted&&<Button type="primary" ghost icon={<CodeOutlined/>} disabled={!!busy} loading={busy==='preview-'+item.id} onClick={()=>void workspace.preview(selected,item.id)}>预览 SQL 与查询范围</Button>}
    </>:<p><strong>还需要：</strong>{suggestion.missing?.map((key:string)=>missing[key]||key).join('、')||suggestion.notice}{suggestion.blocked_metric_ids?.length?'；部分指标尚无可执行口径。':''} 请在下方继续补充。</p>}
   </div>}
   {item.plan&&<QueryPlan plan={item.plan} executionStarted={item.executionStarted} canRun={canRun} busy={!!busy}
    loading={busy==='query-'+item.id} onExecute={()=>void workspace.execute(selected,item.id)} onDismiss={()=>workspace.dismiss(selected,item.id)}/>}
   {item.run&&<QueryReceipt run={item.run} busy={!!thread.busy} loading={busy==='receipt-'+item.id} onRefresh={()=>void workspace.refreshReceipt(selected,item.id)}/>}
   {item.harness&&state.harness&&item.run?.state==='succeeded'&&!item.receiptSummary&&!item.receiptError&&
    <Button disabled={!!busy} onClick={()=>void workspace.explainReceipt(selected,item.id)}>解读查询回执</Button>}
   {item.receiptSummary&&<section className="chat-receipt-explanation" aria-label="查询回执解读">
    <div className="chat-section-heading"><CommentOutlined aria-hidden="true"/><h3>查询回执解读</h3></div>
    <p>{item.receiptSummary}</p>
   </section>}
   {item.receiptError&&<Alert className="chat-turn-alert" type="warning" showIcon title="查询已完成，回执解读未完成" description={item.receiptError}/>}
  </>;
 }

 const historyError = state.listError || thread.historyError;
 return <section className={`chat-workspace ${items.length?'chat-active':'chat-empty'}`} aria-label={config.title+'对话'} data-conversation-id={selected || undefined}>
  {!items.length&&<header className="chat-heading">
   <span className="chat-mode-icon" aria-hidden="true"><CommentOutlined/></span>
   <h1>{config.heading}</h1>
   <p>{onDemo?'本地演示使用合成订单。智能问答需单独配置 Agent。':config.intro}</p>
   {onDemo&&<Button type="primary" style={{marginTop:12}} onClick={()=>onDemo('ec_gmv')}>试算电商 GMV <ArrowRightOutlined/></Button>}
  </header>}
  {!historyReady&&!historyError&&<p className="chat-history-status" role="status">正在恢复对话…</p>}
  {historyError&&<Alert className="chat-history-alert" type="warning" showIcon title={historyError} action={<Button onClick={()=>void workspace.refresh()}>重新加载会话</Button>}/>}
  {busy==='remote'&&<p className="chat-history-status" role="status">本会话正在处理，进度将自动更新。</p>}
  {interrupted&&historyReady&&!items.some(item=>item.id===interrupted)&&<p className="chat-history-status" role="status">本会话有一轮回答已中断，可核对已有记录后重新提问。</p>}
  {!!items.length&&<div className="chat-messages" aria-live="polite">{items.map(item=><article key={item.id}>
   <div className="chat-user-message">{item.question}</div>
   <div className="chat-assistant-message">
    <header className="chat-assistant-heading">
     <span className="chat-assistant-icon" aria-hidden="true"><CommentOutlined/></span>
     <strong className="chat-assistant-name">知衡</strong>
    </header>
    {result(item)}
    {item.error&&<Alert className="chat-turn-alert" type="error" showIcon title={item.error}
      action={selected&&workspace.canRetry(selected,item.id)?<Button disabled={!!busy} onClick={()=>void workspace.retrySend(selected,item.id)}>核对并重试原请求</Button>:undefined}/>}
    {!item.response&&!item.error&&<div className="chat-waiting" role="status"><Spin size="small"/><span>正在查找依据…</span></div>}
   </div>
  </article>)}</div>}
  <form className="chat-composer" onSubmit={e=>{e.preventDefault();void workspace.send()}}>
   <Input.TextArea key={selected || 'empty'} ref={input} aria-label={config.title+'输入'} value={thread.draft} maxLength={3000}
    disabled={composerDisabled} placeholder={config.placeholder} autoSize={{minRows:2,maxRows:6}}
    onChange={e=>workspace.setDraft(e.target.value)}
    onCompositionStart={()=>{composing.current=true}} onCompositionEnd={()=>{composing.current=false}}
    onKeyDown={e=>{
     if(e.key==='Enter'&&!e.shiftKey&&!composing.current&&!e.nativeEvent.isComposing&&e.nativeEvent.keyCode!==229){
      e.preventDefault();void workspace.send();
     }
    }}/>
   <div className="chat-composer-footer">
    <span className="chat-composer-shortcut"><kbd>Enter</kbd> 发送 <span aria-hidden="true">·</span> <kbd>Shift + Enter</kbd> 换行</span>
    <Button type="primary" htmlType="submit" aria-label="发送消息" icon={<ArrowUpOutlined/>} loading={busy==='send'}
     disabled={composerDisabled||thread.draft.trim().length<2}>发送</Button>
   </div>
  </form>
  {!items.length&&<div className="chat-suggestions" aria-label="使用示例">
   {onDemo ? [
    ['ec_gmv_daily','派生指标','GMV 日分布'],
    ['ec_gmv_hourly','派生指标','分小时 GMV'],
    ['ec_gmv_day_change_rate','复合指标','GMV 日环比增长率'],
   ].map(([id,label,text])=><button type="button" key={id} onClick={()=>onDemo(id)}>
     <span className="chat-example-heading">{label}</span>
     <span className="chat-example-text">{text}<ArrowRightOutlined aria-hidden="true"/></span>
   </button>) : config.examples.map(({label,text,icon:ExampleIcon})=><button type="button" key={text} aria-label={text} disabled={composerDisabled} onClick={()=>useExample(text)}>
    <span className="chat-example-heading"><ExampleIcon aria-hidden="true"/>{label}</span>
    <span className="chat-example-text">{text}<ArrowRightOutlined aria-hidden="true"/></span>
   </button>)}
  </div>}
  {!selected&&state.ready&&<p className="chat-footnote">尚未打开会话。<Button type="link" disabled={state.mutating} onClick={()=>void workspace.create()}>新会话</Button></p>}
  <div ref={tail}/>
 </section>;
}
