import React, {useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {App as AntApp, Alert, Badge, Button, Card, Descriptions, Drawer, Empty, Form, Input, Modal, Popconfirm, Select, Space, Spin, Steps, Table, Tabs, Tag, Timeline, Upload} from 'antd';
import {ArrowRightOutlined, AuditOutlined, BookOutlined, CheckCircleOutlined, CodeOutlined, DatabaseOutlined, DownloadOutlined, EditOutlined, FileTextOutlined, FolderOpenOutlined, LinkOutlined, NodeIndexOutlined, PlayCircleOutlined, PlusOutlined, SearchOutlined, SafetyCertificateOutlined, UploadOutlined} from '@ant-design/icons';
import './style.css';
import {Ecommerce} from './Ecommerce';
import {BusinessGraph} from './Ontology';
import {Development} from './Development';
import {DocumentOntology} from './DocumentOntology';
import {QualityEvaluation} from './QualityEvaluation';
import {SemanticWorkbench} from './SemanticWorkbench';
import {MetricGovernancePanel} from './MetricGovernance';
import {MetricWorkbench,WorkbenchTabs} from './MetricWorkbench';
import {metricExamplesHash,parseWorkbenchHash,publishedStandardHash,standardVersionHash} from './MetricWorkbenchModel';
import {readTrialBinding, type CandidateTrialBinding} from './ecommerceTrialView';
import {ChatWorkspace} from './ChatWorkspace';
import {BusinessChatProvider,clearOtherChatSelections} from './BusinessChatProvider';
import {chatInitialPage} from './chatWorkflow';
import {LoginScreen, WorkspaceFrame} from './WorkspaceChrome';
import type {WorkspacePage as Page} from './WorkspaceChrome';
import {WorkspaceAppearance} from './WorkspaceAppearance';
import './workspace-chrome.css';
import './quiet-workbench.css';
import './workspace-motion.css';

type Json = Record<string, any>;
const stateLabels:Json={draft:'草稿',validating:'对账中',validated:'待审核',validation_failed:'对账未通过',approved:'已批准',published:'已发布',rejected:'已退回',queued:'排队中',running:'执行中',succeeded:'完成',failed:'失败',cancelled:'已取消',pending:'待审核',withdrawn:'已撤回',paused:'已暂停',superseded:'已被替代'};
const statusTag=(state:string)=><Tag color={['published','succeeded','approved','validated'].includes(state)?'green':['failed','validation_failed','rejected','withdrawn'].includes(state)?'red':['validating','running','pending'].includes(state)?'gold':'default'}>{stateLabels[state]||state}</Tag>;
const fmtTime=(t:number)=>t?new Date(t*1000).toLocaleString('zh-CN',{hour12:false}):'—';
const money=(v:any)=>v===undefined||v===null?'—':Number(v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
const short=(s:string)=>s?s.slice(0,12):'—';
function graphButtonKey(event: React.KeyboardEvent<SVGGElement>, select: () => void) {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    select();
  }
}
function documentSummary(content:Json|null){
  if(!content?.blocks?.length)return null;
  const text=content.blocks.map((b:Json)=>String(b.text||'')).join('\n');
  try{
    const parsed=JSON.parse(text);
    const lineage=parsed.lineage||{};
    const usage=parsed.usage||{};
    return {name:parsed.name||parsed.display||'',description:parsed.description||parsed.definition||'',tables:lineage.tables||parsed.tables||[],formula:lineage.formula||lineage.measure||'',lastUsed:usage.last_used_at||usage.last_viewed_at||''};
  }catch{
    const description=text.match(/"description"\s*:\s*"([^"]+)/)?.[1]||text.split(/\n+/).map((line:string)=>line.trim()).filter(Boolean).find((line:string)=>!line.startsWith('#'))||'';
    const heading=text.split(/\n+/).map((line:string)=>line.trim()).find((line:string)=>line.startsWith('#'))?.replace(/^#+\s*/,'')||'';
    return {name:heading,description:description.slice(0,600),tables:[],formula:'',lastUsed:''};
  }
}
async function api(path:string,method='GET',body?:unknown):Promise<any>{
  const res=await fetch('/api'+path,{method,credentials:'same-origin',headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});
  const data=await res.json();
  if(!res.ok)throw new Error(typeof data.detail==='string'?data.detail:'输入不符合要求，请检查字段。');
  return data;
}
function routeFromLocation(): {page: Page; hash: string} {
  const hash = window.location.hash;
  const [section] = hash.split('?');
  if (section === '#ec-query' || section === '#ec-catalog') return {page:section==='#ec-query'?'ec_query':'ec_catalog',hash};
  return {page: chatInitialPage(hash), hash};
}
function App(){
  const {message}=AntApp.useApp();
  const [status,setStatus]=useState<Json|null>(null),[route,setRoute]=useState(routeFromLocation),[navOpen,setNavOpen]=useState(false);
  const [browserVisit,setBrowserVisit]=useState(0);
  const [demoRevision,setDemoRevision]=useState(0);
  const page = route.page;
  const [graphTab,setGraphTab]=useState('ontology');
  const [candidateBatch,setCandidateBatch]=useState<string>();
  const section=route.hash.split('?')[0], params=new URLSearchParams(route.hash.split('?')[1]);
  const ecommerceMetric=params.get('metric_id') || 'ec_gmv', candidateBinding=readTrialBinding(params);
  const legacySemantic=['#semantic-management','#ontology-releases','#sources'].includes(section);
  const workbenchRoute=parseWorkbenchHash(route.hash), sampleOrigin=params.get('from_standard') || '';
  const [metrics,setMetrics]=useState<Json[]>([]),[context,setContext]=useState<Json|null>(null),[docs,setDocs]=useState<Json[]>([]),[sources,setSources]=useState<Json[]>([]),[changes,setChanges]=useState<Json[]>([]),[docChanges,setDocChanges]=useState<Json[]>([]),[runs,setRuns]=useState<Json[]>([]);
  const [loading,setLoading]=useState(false),[error,setError]=useState(''),[metricId,setMetricId]=useState('refund_amount'),[metric,setMetric]=useState<Json|null>(null),[search,setSearch]=useState('');
  const [doc,setDoc]=useState<Json|null>(null),[docContent,setDocContent]=useState<Json|null>(null),[docRevision,setDocRevision]=useState('');
  const [docSource,setDocSource]=useState(''),[docShowAll,setDocShowAll]=useState(false),[docOriginalOpen,setDocOriginalOpen]=useState(false);
  const [editingDraft,setEditingDraft]=useState(false);
  const [draftOpen,setDraftOpen]=useState(false),[sourceOpen,setSourceOpen]=useState(false),[userOpen,setUserOpen]=useState(false),[change,setChange]=useState<Json|null>(null),[documentChange,setDocumentChange]=useState<Json|null>(null),[drawer,setDrawer]=useState(false);
  const [ontology,setOntology]=useState<Json|null>(null),[nodeId,setNodeId]=useState('refund'),[edgeIndex,setEdgeIndex]=useState<number|null>(null);
  const [activeRun,setActiveRun]=useState<Json|null>(null),[queryResult,setQueryResult]=useState<Json|null>(null),[validation,setValidation]=useState<Json|null>(null),[busy,setBusy]=useState(false),[users,setUsers]=useState<Json[]>([]),[audit,setAudit]=useState<Json[]>([]);
  const [queryForm]=Form.useForm(),[draftForm]=Form.useForm(),[sourceForm]=Form.useForm(),[userForm]=Form.useForm();
  const canEdit=['admin','reviewer','agent'].includes(status?.user?.role),canApprove=['admin','reviewer'].includes(status?.user?.role),isAdmin=status?.user?.role==='admin';
  const go = (page: Page, hash = page === 'semantic' ? '#workbench' : page === 'ec_catalog' ? '#ec-catalog' : '', replace = false) => {
    if (location.hash !== hash) {
      const url = location.pathname + location.search + hash;
      if (replace) history.replaceState(history.state, '', url);
      else history.pushState(history.state, '', url);
    }
    setRoute({page, hash});
    setSearch('');
    setNavOpen(false);
  };
  const openEcommerce=(mode:'catalog'|'graph'|'query',id='ec_gmv',binding?:CandidateTrialBinding)=>{
    const query=mode==='query';
    const target=new URLSearchParams({metric_id:id});
    if (binding) {
      target.set('candidate_id',binding.id); target.set('candidate_hash',binding.content_hash);
      if (binding.standard_id && binding.standard_version) {
        target.set('standard_id',binding.standard_id); target.set('standard_version',String(binding.standard_version));
      }
    }
    let from=page==='semantic' ? route.hash : params.get('return_to');
    if(section==='#metric-examples') from=metricExamplesHash(id,sampleOrigin);
    if(binding?.standard_id && workbenchRoute.published) from=publishedStandardHash(binding.standard_id);
    else if(binding?.standard_id && workbenchRoute.standards) from=standardVersionHash(binding.standard_id);
    if (from && chatInitialPage(from)==='semantic') target.set('return_to',from);
    go(query?'ec_query':'ec_catalog',(query?'#ec-query?':'#ec-catalog?')+target);
  };
  const navigateWorkbench=(hash:string,replace=false)=>go('semantic',hash,replace);
  const returnToWorkbench=()=>navigateWorkbench(chatInitialPage(params.get('return_to')||'')==='semantic' ? params.get('return_to')! : '#workbench');
  useEffect(() => {
    const followHash = () => {
      setRoute(routeFromLocation());
      setBrowserVisit(visit => visit + 1);
      setSearch('');
      setNavOpen(false);
    };
    window.addEventListener('hashchange', followHash);
    return () => window.removeEventListener('hashchange', followHash);
  }, []);
  const fail=(e:any)=>message.error(e.message||String(e));
  async function reload(){
    setLoading(true);setError('');
    const paths=['/catalog','/context','/knowledge','/sources','/runs','/document-changes',...(canEdit?['/changes']:[])];
    const result=await Promise.allSettled(paths.map(p=>api(p)));
    const setters=[setMetrics,setContext,(d:Json)=>setDocs(d.items),setSources,setRuns,setDocChanges,setChanges];
    result.forEach((r,i)=>{if(r.status==='fulfilled')setters[i](r.value);else if(i<4){setError(r.reason.message);setQueryResult(null);setValidation(null);setDocContent(null);if(i===1)setContext(null)}});
    setLoading(false);
  }
  useEffect(()=>{api('/status').then(setStatus).catch(e=>setError(e.message))},[]);
  useEffect(()=>{if(status)clearOtherChatSelections(status.user?.id)},[status]);
  useEffect(()=>{setQueryResult(null);setValidation(null);setDoc(null);setDocContent(null);setChange(null);setDocumentChange(null);setDrawer(false);setOntology(null);setRoute(routeFromLocation());if(status?.user)reload()},[status?.user?.id]);
  useEffect(()=>{if(status?.user&&page==='metrics')api('/metrics/'+metricId).then(setMetric).catch(e=>{setMetric(null);setError(e.message)})},[page,metricId,metrics]);
  useEffect(()=>{if(status?.user&&page==='ontology')api('/ontology').then(setOntology).catch(fail)},[page]);
  useEffect(()=>{if(status?.user&&page==='settings'&&isAdmin){api('/users').then(setUsers).catch(fail);api('/audit').then(setAudit).catch(fail)}},[page,status?.user?.id]);
  async function openDoc(id:string){
    try{const d=await api('/knowledge/'+id);setDoc(d);setDocContent(null);setDocRevision(d.selected_revision||'');setDocOriginalOpen(false);go('knowledge');if(d.selected_revision)setDocContent(await api(`/knowledge/${id}/versions/${d.selected_revision}`))}catch(e){fail(e)}
  }
  async function selectRevision(id:string){
    if(!doc)return;setDocRevision(id);setDocContent(null);setDocOriginalOpen(false);try{setDocContent(await api(`/knowledge/${doc.id}/versions/${id}`))}catch(e){fail(e)}
  }
  async function waitRun(created:Json){
    setActiveRun(created);
    for(let i=0;i<100;i++){
      const r=await api('/runs/'+created.id);setActiveRun(r);
      if(r.state==='succeeded')return r;
      if(['failed','cancelled'].includes(r.state))throw new Error(r.error||'运行已取消。');
      await new Promise(resolve=>setTimeout(resolve,650));
    }
    throw new Error('仍在运行，可在运行记录中继续查看。');
  }
  async function query(values:Json){
    setBusy(true);setQueryResult(null);
    try{const r=await waitRun(await api('/query','POST',values));setQueryResult(r);await reload();message.success('查询完成，已保存执行回执。')}catch(e){fail(e)}finally{setBusy(false)}
  }
  async function validateAll(){
    setBusy(true);
    try{const r=await waitRun(await api('/validation','POST'));setValidation(r.result);await reload();message.success(`完成 ${r.result.passed_count}/${r.result.count} 项对账`)}catch(e){fail(e)}finally{setBusy(false)}
  }
  async function openChange(id:string){try{setChange(await api('/changes/'+id));setDocumentChange(null);setDrawer(true)}catch(e){fail(e)}}
  async function changeAction(action:string,approve=true){
    if(!change)return;setBusy(true);
    try{
      if(action==='validate')await waitRun(await api(`/changes/${change.id}/validate`,'POST'));
      else await api(`/changes/${change.id}/${action}`,'POST',{expected_hash:change.content_hash,approve});
      setChange(await api('/changes/'+change.id));await reload();message.success(action==='publish'?'已发布新的历史复算版本。':'状态已更新。');
    }catch(e){fail(e)}finally{setBusy(false)}
  }
  async function saveDraft(values:Json){
    if(!metric&&!editingDraft)return;setBusy(true);
    try{const {reason,...fields}=values;const c=editingDraft&&change?await api(`/changes/${change.id}`,'PATCH',{changes:fields,expected_hash:change.content_hash}):await api(`/metrics/${metricId}/drafts`,'POST',{changes:fields,reason});setDraftOpen(false);go('changes');await reload();setChange(c);setDocumentChange(null);setDrawer(true);message.success('草稿已保存，下一步运行独立对账。')}catch(e){fail(e)}finally{setBusy(false)}
  }
  const evidenceList=(refs:Json[]=[])=><div className="evidence-list">{refs.map(r=><button className="evidence-item" key={r.object_id} onClick={()=>openDoc(r.object_id)}><FileTextOutlined/><span><b>{r.name}</b><small>固定版本 · {short(r.revision_id)}</small></span><ArrowRightOutlined/></button>)}</div>;
  const checksTable=(data:Json)=><><div className="validation-summary"><CheckCircleOutlined/><span><b>{data.passed_count} / {data.count}</b> 项对账一致</span><Tag color={data.passed?'green':'red'}>{data.passed?'通过':'存在差异'}</Tag></div><Table<Json> size="small" rowKey={r=>r.group+r.metric_id+String(data.checks.indexOf(r))} dataSource={data.checks} pagination={{pageSize:10,showSizeChanger:false}} columns={[{title:'日期 / 分组',dataIndex:'group'},{title:'指标',dataIndex:'label'},{title:'预期',dataIndex:'expected'},{title:'实际',dataIndex:'actual'},{title:'差额',dataIndex:'difference',render:(v,r)=><span className={r.passed?'good':'bad'}>{v}</span>}]} scroll={{x:560}}/></>;
  const filteredDocs=docs.filter(d=>{const text=String(d.name||'')+' '+String(d.source_name||'');return (!search||text.toLowerCase().includes(search.toLowerCase()))&&(!docSource||d.source_name===docSource)});
  const sourceCounts=filteredDocs.reduce((acc:Record<string,number>,item:Json)=>{const key=item.source_name||'未命名来源';acc[key]=(acc[key]||0)+1;return acc},{});
  const displayDocs=docShowAll?filteredDocs:filteredDocs.slice(0,24);
  const selectedDocSummary=documentSummary(docContent);
  if(!status)return <div className="loading-screen">{error?<Alert type="error" title="服务暂不可用" description={error}/>:<Spin tip="正在连接工作空间"/>}</div>;
  if(!status.user) return <LoginScreen setup={status.requires_setup} busy={busy} onSubmit={async values => {
    setBusy(true);
    try {
      await api(status.requires_setup ? '/setup' : '/login', 'POST', values);
      setStatus(await api('/status'));
    } catch (e) { fail(e); }
    finally { setBusy(false); }
  }} />;

  return <>
    <BusinessChatProvider key={status.user.id} actorId={status.user.id}>
    <WorkspaceFrame page={page} username={status.user.username} role={status.user.role}
      refreshing={loading} navOpen={navOpen} onNavChange={setNavOpen}
      onChat={() => go('chat')}
      onTool={key => {
        if (key === 'ec_graph') { setCandidateBatch(undefined); setGraphTab('ontology'); }
        go(key);
      }}
      onRefresh={reload} onLogout={async endSession => {
        try { await api('/logout','POST'); endSession(); setStatus({...status,user:null}); setNavOpen(false); setMetrics([]); setContext(null); }
        catch (e) { fail(e); }
      }}>
    {error&&<Alert type="warning" showIcon closable onClose={()=>setError('')} title="部分内容暂时不可用" description={error} style={{marginBottom:20}}/>}
    <div hidden={page!=='chat'}><ChatWorkspace role={status.user.role} onDemo={status.demo?id=>openEcommerce("query",id):undefined}/></div>
    {page==='semantic'&&legacySemantic&&<SemanticWorkbench key={route.hash} role={status.user.role} onWorkbench={()=>navigateWorkbench('#workbench')}/>}
    {page==='semantic'&&!legacySemantic&&section!=='#metric-examples'&&<MetricWorkbench key={demoRevision} role={status.user.role} hash={route.hash}
      browserVisit={browserVisit} navigate={navigateWorkbench}
      demoImport={status.demo && canApprove && <Button loading={busy} onClick={async()=>{
        setBusy(true);
        try {
          const receipt=await api('/semantic/v1/metric-governance/import','POST',{
            include_code_metrics:true,include_recent_cards:false,idempotency_key:crypto.randomUUID()
          });
          message.success('已核对 '+receipt.code_metrics+' 条本地定义，审核与上架需单独操作。');
          navigateWorkbench('#workbench');
          setDemoRevision(v=>v+1);
        } catch(e){fail(e)} finally {setBusy(false)}
      }}>导入演示指标</Button>}
      onTrial={(id,binding)=>openEcommerce('query',id,binding)} onCatalog={id=>openEcommerce('catalog',id)}
      onLegacy={()=>navigateWorkbench('#metric-sources')} onExample={()=>navigateWorkbench(metricExamplesHash('',workbenchRoute.published?.id))}
      legacySources={canApprove && section==='#metric-sources' && <MetricGovernancePanel role={status.user.role} initialScope="all"
        onOpenMetric={id=>openEcommerce('catalog',id)} onOpenTrial={(id,binding)=>openEcommerce('query',id,binding)}/>}/>}
    {page==='semantic'&&section==='#metric-examples'&&<Ecommerce key={route.hash} mode="catalog" sample role={status.user.role} initialMetricId={ecommerceMetric}
      onMode={openEcommerce} onReturnToPublished={()=>navigateWorkbench(publishedStandardHash(sampleOrigin))}
      workbenchTabs={<WorkbenchTabs role={status.user.role} active="examples" publishedId={sampleOrigin} navigate={navigateWorkbench}/>} onKnowledge={()=>go('knowledge')}/>}
    {page==='ec_graph'&&<BusinessGraph initialTab={graphTab} candidateBatch={candidateBatch} role={status.user.role} onQuery={id=>openEcommerce('query',id)}/>}
    {page==='ec_evaluation'&&<QualityEvaluation onBack={()=>go('knowledge')} onConfigure={()=>go('settings')}/>}
    {(page==='ec_catalog'||page==='ec_query')&&(candidateBinding===null?<Alert type="warning" title="试算链接缺少完整的候选版本" action={<Button onClick={returnToWorkbench}>返回指标工作台</Button>}/>:
      <Ecommerce onGovernance={canApprove?()=>go('semantic','#metric-sources'):undefined} key={route.hash} initialMetricId={ecommerceMetric}
        strictCatalog={params.has('metric_id')} candidateBinding={candidateBinding} onWorkbench={params.has('return_to')||page==='ec_catalog'?returnToWorkbench:undefined}
        mode={page==='ec_query'?'query':'catalog'} role={status.user.role} onMode={openEcommerce} onKnowledge={()=>go('knowledge')}/>)}
    {page==='home'&&<><div className="page-heading"><div><h1>让每个指标，都有依据。</h1><p>从业务定义到数据结果，在这里建立可追溯的工作流程。</p></div><Button type="primary" size="large" aria-label="运行查询" icon={<PlayCircleOutlined/>} onClick={()=>{go('query');queryForm.setFieldsValue({metrics:['refund_amount'],dimensions:['fund_date'],start:'2026-10-09',end:'2026-10-13'})}}>开始一次查询</Button></div><div className="stat-grid">{[[metrics.length,'可复算指标','固定历史模型',<DatabaseOutlined/>],[docs.length,'知识资产','版本与原文可追溯',<BookOutlined/>],[changes.filter(c=>!['published','rejected'].includes(c.state)).length+docChanges.length,'待处理修订','检查差异后再发布',<AuditOutlined/>],[runs.filter(r=>r.state==='succeeded').length,'已完成运行','当前账号最近 30 次',<CheckCircleOutlined/>]].map(([value,label,note,icon],i)=><div className="stat-card" key={i}><div className="stat-top">{label}<span>{icon}</span></div><strong>{value}</strong><small>{note}</small></div>)}</div><div className="home-grid"><Card className="feature-card"><Tag color="cyan">首个业务场景</Tag><h2>读懂一笔退款，<br/>连接规则、关系与数值。</h2><p>退款金额按实际退款成功时间归日，售后状态不代替资金凭证。先查清定义，再执行计算。</p><div className="flow-pills"><span><FileTextOutlined/> 业务依据</span><ArrowRightOutlined/><span><NodeIndexOutlined/> 退款流水</span><ArrowRightOutlined/><span><DatabaseOutlined/> 退款金额</span></div><Button onClick={()=>{setMetricId('refund_amount');go('metrics')}}>打开退款指标 <ArrowRightOutlined/></Button></Card><Card title="需要你关注" extra={<Button type="link" onClick={()=>go('changes')}>查看全部</Button>}>{changes.filter(c=>!['published','rejected'].includes(c.state)).slice(0,3).map(c=><button className="task-row" key={c.id} onClick={()=>{go('changes');openChange(c.id)}}><span className="task-icon"><AuditOutlined/></span><span><b>{c.payload.label}</b><small>{c.reason}</small></span>{statusTag(c.state)}</button>)}{!changes.some(c=>!['published','rejected'].includes(c.state))&&<div className="quiet-state"><CheckCircleOutlined/><b>当前没有待处理指标修订</b><p>修改口径后，校验与审批会在这里汇集。</p></div>}<div className="notice"><b>验证范围</b><p>13 条合成流水 · 5 日演示基准。仅用于本机验证，不含真实交易。</p></div></Card></div><Card title="从这些指标开始" extra={<Button type="link" onClick={()=>go('metrics')}>全部指标 <ArrowRightOutlined/></Button>}><Table rowKey="metric_id" dataSource={metrics} pagination={false} onRow={r=>({onClick:()=>{setMetricId(r.metric_id);go('metrics')},className:'clickable'})} columns={[{title:'业务指标',render:(_,r)=><span className="metric-name"><DatabaseOutlined/>{r.definition.label}<small>{r.metric_id}</small></span>},{title:'业务域',render:()=> <Tag>电商资金</Tag>},{title:'口径版本',render:(_,r)=>`v${r.number}`},{title:'状态',render:(_,r)=>r.availability==='ready'?<Tag color="green">历史可复算</Tag>:<Tag color="orange">{r.blocker||'已撤回'}</Tag>},{title:'单位',render:(_,r)=>r.definition.unit}]} scroll={{x:650}}/></Card></>}
    {page==='metrics'&&<><div className="page-heading"><div><h1>指标工作室</h1><p>把业务含义、计算口径和数据证据放在一起。</p></div><Tag className="scope-tag">历史复算 · 非生产批准</Tag></div><div className="metric-workspace"><div className="metric-picker"><Input prefix={<SearchOutlined/>} placeholder="搜索指标名称" value={search} onChange={e=>setSearch(e.target.value)}/>{metrics.filter(m=>(m.definition.label+m.metric_id).includes(search)).map(m=><button key={m.metric_id} onClick={()=>setMetricId(m.metric_id)} className={metricId===m.metric_id?'selected':''}><span className="picker-icon"><DatabaseOutlined/></span><span><b>{m.definition.label}</b><small>{m.metric_id}</small></span><span className="version-chip">v{m.number}</span></button>)}<div className="picker-note"><SafetyCertificateOutlined/> 五个指标共享一套已锁定的历史数据与独立对账基准。</div></div><div className="metric-detail">{metric?<><div className="detail-heading"><div><Space><Tag color="cyan">{metric.definition.domain}</Tag><Tag>v{metric.number}</Tag>{metric.state==='withdrawn'&&statusTag('withdrawn')}</Space><h2>{metric.definition.label}</h2><span className="code-id">{metric.metric_id}</span></div><Space wrap><Button aria-label="运行查询" icon={<PlayCircleOutlined/>} onClick={()=>{go('query');queryForm.setFieldsValue({metrics:[metricId],dimensions:['fund_date'],start:'2026-10-09',end:'2026-10-13'})}}>运行查询</Button>{canEdit&&<Button type="primary" aria-label="创建修订" icon={<EditOutlined/>} onClick={()=>{setEditingDraft(false);draftForm.resetFields();draftForm.setFieldsValue({...metric.definition,reason:''});setDraftOpen(true)}}>创建修订</Button>}</Space></div><Tabs items={[
      {key:'definition',label:'定义与依据',children:<div className="detail-body"><div className="definition-callout"><span>业务定义</span><p>{metric.definition.definition}</p></div><Descriptions column={2} items={[{key:'owner',label:'负责人',children:metric.definition.owner},{key:'unit',label:'计量单位',children:metric.definition.unit},{key:'grain',label:'数据粒度',children:metric.definition.grain,span:2},{key:'time',label:'业务时间',children:metric.definition.time_rule,span:2},{key:'tz',label:'时区',children:metric.definition.timezone},{key:'null',label:'空值策略',children:metric.definition.null_policy}]}/><div className="section-title">口径依据 <span>每份资料引用固定版本</span></div>{evidenceList(metric.evidence_refs)}<Alert type="info" showIcon title="这是一份历史复算定义" description="与日报一致不代表源系统无漏数，也不代表已经完成独立渠道账单或生产全量核验。"/></div>},
      {key:'mapping',label:'映射与粒度',children:<div className="detail-body"><div className="formula"><CodeOutlined/><span>{metric.definition.op==='difference'?`${metric.definition.left} − ${metric.definition.right}`:metric.definition.op==='filtered_count'?`COUNT · ${metric.definition.direction}`:`SUM(用户资金金额) · ${metric.definition.direction}`}</span></div><Descriptions column={1} bordered size="small" items={[{key:'source',label:'来源字段',children:metric.definition.source_field},{key:'grain',label:'粒度',children:metric.definition.grain},{key:'range',label:'覆盖范围',children:'2026-10-09 至 2026-10-13；快照 2026-10-13'},{key:'precision',label:'金额精度',children:'DECIMAL(20,2)；接口保留十进制字符串'}]}/><div className="section-title">允许的分析维度</div><Table size="small" pagination={false} rowKey="key" dataSource={Object.entries(context?.dimensions||{}).map(([key,v])=>({key,...v as Json}))} columns={[{title:'业务维度',dataIndex:'label'},{title:'源字段',dataIndex:'source_field'},{title:'转换规则',dataIndex:'transform',render:v=>v||'保持原值'}]} scroll={{x:540}}/></div>},
      {key:'validation',label:'试算与对账',children:<div className="detail-body"><div className="inline-heading"><div><h3>独立日报对账</h3><p>5 个业务分组 × 5 个指标，另加 5 项合计比较。</p></div><Button type="primary" loading={busy} icon={<CheckCircleOutlined/>} onClick={validateAll} disabled={!canEdit}>重新运行对账</Button></div>{validation?checksTable(validation):<Empty description="点击运行，取得当前模型的实际验证结果。"/>}</div>},
      {key:'impact',label:'关联与影响',children:<div className="detail-body"><div className="relation-line"><span>业务口径文档</span><ArrowRightOutlined/><span>资金事件映射</span><ArrowRightOutlined/><b>{metric.definition.label}</b></div><Alert type="info" showIcon title="当前已登记的影响范围" description={['paid_amount','refund_amount'].includes(metricId)?'此指标是“上报资金净额”的组成部分；修改后会重新验证全部五个指标。尚未接入线上报表血缘，其他影响未知。':'本地查询结果与验证报告依赖此指标。尚未接入线上报表血缘，其他影响未知。'}/><Button style={{marginTop:20}} icon={<NodeIndexOutlined/>} onClick={()=>go('ontology')}>查看业务对象关系</Button></div>},
      {key:'versions',label:'版本与审核',children:<div className="detail-body"><Timeline items={metric.versions?.map((v:Json)=>({color:'green',content:<div><b>v{v.number} · 历史复算版本</b><p>{fmtTime(v.created)} · {v.actor}</p><code>内容摘要 {short(v.content_hash)}</code></div>}))}/>{canApprove&&metric.state==='active'&&<Popconfirm title="撤回后，相关查询和旧运行结果将不可读。" onConfirm={async()=>{try{await api(`/metrics/${metricId}/withdraw`,'POST',{expected_hash:metric.content_hash,approve:true});await reload()}catch(e){fail(e)}}}><Button danger>撤回当前指标</Button></Popconfirm>}</div>}
    ]}/></>:<Empty description="选择一个可访问的指标"/>}</div></div></>}
    {page==='query'&&<><div className="page-heading"><div><h1>查询探索</h1><p>选择已登记指标与维度。每次查询都保存实际模型版本和执行回执。</p></div><Tag>数据截至 2026-10-13</Tag></div><Card className="query-builder"><Form form={queryForm} layout="vertical" onFinish={query} initialValues={{metrics:['refund_amount'],dimensions:['fund_date'],start:'2026-10-09',end:'2026-10-13'}}><div className="query-fields"><Form.Item name="metrics" label="业务指标" rules={[{required:true}]}><Select mode="multiple" options={metrics.map(m=>({label:m.definition.label,value:m.metric_id,disabled:m.state!=='active'||m.availability!=='ready'}))}/></Form.Item><Form.Item name="dimensions" label="分组维度"><Select mode="multiple" options={Object.entries(context?.dimensions||{}).map(([value,v])=>({value,label:(v as Json).label}))}/></Form.Item><Form.Item name="start" label="开始日期"><Input type="date"/></Form.Item><Form.Item name="end" label="结束日期"><Input type="date"/></Form.Item></div><div className="query-footer"><span><DatabaseOutlined/> 合成支付资金归档 · 13 条合成明细</span><Space>{busy&&activeRun&&<Button onClick={()=>api(`/runs/${activeRun.id}/cancel`,'POST').catch(fail)}>取消运行</Button>}<Button type="primary" htmlType="submit" aria-label="运行查询" icon={<PlayCircleOutlined/>} loading={busy}>运行查询</Button></Space></div></Form></Card>{busy&&<Alert style={{marginBottom:20}} type="info" showIcon title="正在编译与执行" description="实际执行 BSL 编译的 SQL，不使用预置结果。"/>}{queryResult?<Card title={<Space><CheckCircleOutlined style={{color:'#267b5d'}}/>查询结果<Tag color="green">执行完成</Tag></Space>} extra={<Button icon={<DownloadOutlined/>} href={`/api/runs/${queryResult.id}/export`}>导出 CSV</Button>}><Tabs items={[{key:'results',label:'结果数据',children:<>{queryResult.result.data_state==='no_data'&&<Alert type="info" showIcon title="所选条件没有匹配明细，未补零。"/>}<Table rowKey={(_,i)=>String(i)} dataSource={queryResult.result.rows} pagination={{pageSize:10}} columns={Object.keys(queryResult.result.rows[0]||{}).map(key=>({title:context?.dimensions?.[key]?.label||metrics.find(m=>m.metric_id===key)?.definition.label||key,dataIndex:key,render:(v:any)=>key.endsWith('amount')?<span className="number">{money(v)}</span>:String(v)}))} scroll={{x:true}}/><p className="muted">金额单位为元；这是归档覆盖范围内的结果，不代表当前线上数据。</p></>},{key:'sql',label:'执行 SQL',children:<pre className="code-block">{queryResult.result.sql}</pre>},{key:'receipt',label:'查询回执',children:<><Descriptions bordered column={1} size="small" items={[{key:'id',label:'查询编号',children:queryResult.id},{key:'time',label:'执行时间',children:fmtTime(queryResult.result.executed_at)},{key:'data',label:'数据快照',children:queryResult.result.metadata.snapshot},{key:'capture',label:'原始采集时间',children:queryResult.result.metadata.captured_at},{key:'engine',label:'执行引擎',children:queryResult.result.engine},{key:'models',label:'实际模型版本',children:<pre>{JSON.stringify(queryResult.versions,null,2)}</pre>}]}/><div className="section-title">使用的原文依据</div>{evidenceList(queryResult.evidence_refs)}</>}]} /></Card>:<Card><div className="query-empty"><SearchOutlined/><h3>从一个明确的业务问题开始</h3><p>试试按资金日期查询“用户退款金额”。</p><div className="empty-steps"><span>选择口径</span><span>确认范围</span><span>执行与追溯</span></div></div></Card>}<Card title="最近运行" style={{marginTop:20}}><Table size="small" rowKey="id" dataSource={runs} pagination={{pageSize:5}} columns={[{title:'运行',render:(_,r)=><code>{short(r.id)}</code>},{title:'类型',render:(_,r)=>r.kind==='validation'?'独立对账':'指标查询'},{title:'状态',render:(_,r)=>statusTag(r.state)},{title:'时间',dataIndex:'created',render:fmtTime},{title:'操作',render:(_,r)=><Button type="link" disabled={r.state!=='succeeded'} onClick={async()=>{try{const fresh=await api('/runs/'+r.id);if(fresh.kind==='query')setQueryResult(fresh);else{setValidation(fresh.result);go('metrics')}}catch(e){setQueryResult(null);fail(e)}}}>查看回执</Button>}]} scroll={{x:570}}/></Card></>}
    {page==='knowledge'&&<><div className="page-heading"><div><h1>文档知识</h1><p>先看摘要、来源和审核状态，再按需要展开原文或生成候选。</p>{canApprove&&<Button onClick={()=>go('ec_evaluation')}>文档质量评测</Button>}</div>{isAdmin&&<Space><Upload showUploadList={false} beforeUpload={file=>{(async()=>{try{const res=await fetch('/api/uploads?filename='+encodeURIComponent(file.name)+'&auto_ontology=false',{method:'POST',body:file});const data=await res.json();if(!res.ok)throw new Error(data.detail);message.success('文件已接入，请在原文页人工确认后再提取本体。');await reload()}catch(e){fail(e)}})();return false}}><Button type="primary" icon={<UploadOutlined/>}>接入文档</Button></Upload></Space>}</div><div className="knowledge-layout"><Card className="document-list" title={<Space><span>资料目录</span><Tag>{filteredDocs.length} 份</Tag></Space>}><Input prefix={<SearchOutlined/>} placeholder="搜索名称或来源" value={search} onChange={e=>{setSearch(e.target.value);setDocShowAll(false)}} allowClear style={{marginBottom:10}}/><Select value={docSource||undefined} allowClear placeholder="按来源筛选" style={{width:"100%",marginBottom:12}} onChange={value=>{setDocSource(value||"");setDocShowAll(false)}} options={Object.entries(sourceCounts).map(([label,count])=>({label:label+" · "+count+" 份",value:label}))}/><div className="document-list-note">先选资料看摘要；原文和 SQL 默认收起，减少滚动。</div>{displayDocs.map(d=><button className={'document-row '+(doc?.id===d.id?'selected':'')} key={d.id} onClick={()=>openDoc(d.id)}><FileTextOutlined/><span><b>{d.source_name||d.name}</b><small>{d.name}</small><Tag color={d.has_pending?'gold':'green'}>{d.has_pending?'存在待审更新':d.has_current?'现行参考':'待处理'}</Tag></span></button>)}{filteredDocs.length>24&&<Button type="link" block onClick={()=>setDocShowAll(v=>!v)}>{docShowAll?'收起目录':'显示全部 '+filteredDocs.length+' 份资料'}</Button>}{!filteredDocs.length&&<Empty description="没有符合条件的资料"/>}</Card><Card className="document-reader">{doc?<><div className="inline-heading"><div><Tag>{doc.type}</Tag><h2>{doc.source_name||doc.name}</h2><p className="muted">{doc.name}</p></div><Button icon={<DownloadOutlined/>} href={`/api/knowledge/${doc.id}/original/${docRevision}`} disabled={!docRevision}>原件</Button></div><div className="reader-toolbar"><span>阅读版本</span><Select value={docRevision} onChange={selectRevision} style={{minWidth:260}} options={doc.revisions.filter((r:Json)=>r.readable).map((r:Json)=>({value:r.id,label:`${r.is_current?'现行 · ':''}${short(r.id)} · ${stateLabels[r.state]||r.state}`}))}/><span className="muted">{docContent?.characters?.toLocaleString()} 字符</span></div>{selectedDocSummary&&<Card size="small" className="document-summary" title="来源摘要"><Descriptions size="small" column={1} items={[["业务定义",selectedDocSummary.description],["来源表",selectedDocSummary.tables?.join("、")],["度量或字段",selectedDocSummary.formula],["最近使用",selectedDocSummary.lastUsed]].filter(([,value])=>value).map(([label,value])=>({key:String(label),label:String(label),children:String(value)}))}/><p className="muted">摘要来自当前版本原文。未识别的内容保留在原文中，人工审核时以原文定位为准。</p></Card>}{docContent?<details className="document-original"><summary>查看原文与 SQL（{docContent.characters?.toLocaleString()||0} 字符）</summary><div className="document-blocks">{docContent.blocks.map((b:Json)=><section key={b.id} id={b.id}><div className="locator"><LinkOutlined/> {b.locator}<code>{short(b.id)}</code></div><pre>{b.text}</pre></section>)}</div></details>:<Empty description="该版本没有可读取内容"/>}{status.user.role!=='reader'&&<DocumentOntology key={doc.id} doc={doc} revision={docRevision} role={status.user.role} onPublished={()=>{reload();openDoc(doc.id)}} onReview={batch=>{setCandidateBatch(batch);setGraphTab('candidates');go('ec_graph')}}/>}</>:<div className="query-empty"><FolderOpenOutlined/><h3>选择一份资料，查看定义的来处</h3><p>支持原文、位置定位、版本阅读和受权限控制的下载。</p></div>}</Card></div></>}
    {page==='ontology'&&<><div className="page-heading"><div><h1>业务本体</h1><p>明确对象是什么、如何识别，以及它们之间的业务关系。</p></div><Tag color="gold">类型模型 · 待逐项确认</Tag></div>{ontology?<><div className="ontology-layout"><Card className="graph-card" title="电商资金关系" extra={<Tag>类型视图 / 非业务实例</Tag>}><svg className="ontology-graph" viewBox="0 0 850 470" role="group" aria-label="电商资金类型关系图"><defs><marker id="edge-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,0 L10,5 L0,10" fill="#93a9a2"/></marker></defs>{ontology.edges.map((e:Json,i:number)=>{const pos:Json={order:[220,100],shop:[620,100],payment:[220,250],funder:[620,250],refund:[220,400],aftersale:[620,400]};const a=pos[e.source],b=pos[e.target];const vertical=a[0]===b[0];return <g key={i} className={'graph-edge '+(edgeIndex===i?'selected':'')} tabIndex={0} role="button" aria-label={e.label} onClick={()=>setEdgeIndex(i)} aria-pressed={edgeIndex===i} onKeyDown={event=>graphButtonKey(event,()=>setEdgeIndex(i))}><path d={vertical?`M${a[0]},${a[1]+(b[1]>a[1]?38:-38)} L${b[0]},${b[1]+(b[1]>a[1]?-42:42)}`:`M${a[0]+(b[0]>a[0]?95:-95)},${a[1]} L${b[0]+(b[0]>a[0]?-98:98)},${b[1]}`} markerEnd="url(#edge-arrow)"/><text x={vertical?a[0]+18:(a[0]+b[0])/2} y={(a[1]+b[1])/2-12} textAnchor={vertical?'start':'middle'}>{e.label}</text></g>})}{ontology.nodes.map((n:Json)=>{const pos:Json={order:[220,100],shop:[620,100],payment:[220,250],funder:[620,250],refund:[220,400],aftersale:[620,400]};const [x,y]=pos[n.id];return <g key={n.id} tabIndex={0} role="button" aria-label={n.label} className={'graph-node '+(nodeId===n.id?'selected':'')} onClick={()=>{setNodeId(n.id);setEdgeIndex(null)}} aria-pressed={nodeId===n.id} onKeyDown={event=>graphButtonKey(event,()=>{setNodeId(n.id);setEdgeIndex(null)})}><rect x={x-90} y={y-36} width="180" height="72" rx="12"/><text x={x} y={y-2} textAnchor="middle">{n.label}</text><text className="node-kind" x={x} y={y+20} textAnchor="middle">{n.kind}</text></g>})}</svg><p className="graph-caption">点击对象查看身份和定义；点击关系查看约束。连线不代表因果或金额分摊。</p></Card><Card className="ontology-inspector" title={edgeIndex===null?'对象定义':'关系约束'}>{edgeIndex===null?(()=>{const n=ontology.nodes.find((n:Json)=>n.id===nodeId);return <><Tag color="cyan">{n.kind}</Tag><h2>{n.label}</h2><p>{n.description}</p><div className="section-title">身份规则</div><div className="identity-rule">{n.identity}</div></>})():<><Tag>候选关系定义</Tag><h2>{ontology.edges[edgeIndex].label}</h2><p>{ontology.edges[edgeIndex].constraint}</p><Alert type="info" title="关系需要逐项业务确认" description="当前展示来源支持的参考类型模型，尚未导入业务实例。"/></>}<div className="section-title">参考依据</div>{evidenceList(ontology.evidence_refs.slice(0,2))}</Card></div><Card title="关系列表" style={{marginTop:20}}><Table rowKey={(_,i)=>String(i)} dataSource={ontology.edges} pagination={false} columns={[{title:'起点',dataIndex:'source',render:v=>ontology.nodes.find((n:Json)=>n.id===v)?.label},{title:'关系',dataIndex:'label'},{title:'终点',dataIndex:'target',render:v=>ontology.nodes.find((n:Json)=>n.id===v)?.label},{title:'约束',dataIndex:'constraint'}]} scroll={{x:550}}/></Card></>:<Empty description="关系模型暂不可用"/>}</>}
    {page==='changes'&&<><div className="page-heading"><div><h1>变更中心</h1><p>核对变化的依据和影响，让新版本经过验证后生效。</p></div><Tag>批准与发布分开</Tag></div><div className="workflow-bar"><span>创建草稿</span><ArrowRightOutlined/><span>独立对账</span><ArrowRightOutlined/><span>业务审核</span><ArrowRightOutlined/><span>发布版本</span></div><Card><Tabs items={[{key:'metrics',label:`指标修订 (${changes.length})`,children:<Table rowKey="id" dataSource={changes} pagination={{pageSize:8}} onRow={r=>({onClick:()=>openChange(r.id),className:'clickable'})} columns={[{title:'修订对象',render:(_,r)=><b>{r.payload.label}</b>},{title:'修订原因',dataIndex:'reason',ellipsis:true},{title:'状态',dataIndex:'state',render:statusTag},{title:'提交人',dataIndex:'actor'},{title:'更新时间',dataIndex:'updated',render:fmtTime},{title:'',render:()=> <ArrowRightOutlined/>}]} scroll={{x:660}}/>},{key:'documents',label:`知识更新 (${docChanges.length})`,children:<Table rowKey="id" dataSource={docChanges} pagination={{pageSize:8}} columns={[{title:'资料',dataIndex:'name'},{title:'来源',dataIndex:'source_name'},{title:'状态',render:()=>statusTag('pending')},{title:'操作',render:(_,r)=><Button type="link" onClick={async()=>{try{setDocumentChange(await api('/document-changes/'+r.id));setChange(null);setDrawer(true)}catch(e){fail(e)}}}>查看差异与审核</Button>}]} scroll={{x:500}}/>}]} /></Card></>}
    {page==='settings'&&<><div className="page-heading"><div><h1>连接与运行</h1><p>清楚了解数据从哪里来、什么已接入，以及哪些能力尚待完成。</p></div>{isAdmin&&<Button type="primary" icon={<PlusOutlined/>} onClick={()=>setSourceOpen(true)}>登记资料来源</Button>}</div><div className="integration-grid">{[['合成资金归档','已接入','13 条合成明细 / 5 日独立基准','green'],['本地知识治理','已接入','版本、证据、审核与后台采集；模型配置见下方设置','green'],status.demo?['本地演示库','合成订单','DuckDB · 仅供 GMV 系列试算','blue']:['电商数仓','只读试算','复用 ec 连接；仅受限模板，尚未正式发布','blue'],['持久化','本机 SQLite','独立数据文件；PostgreSQL 待迁移','blue']].map(([title,state,desc,color])=><Card key={title}><DatabaseOutlined className="integration-icon"/><h3>{title}</h3><Tag color={color}>{state}</Tag><p>{desc}</p></Card>)}</div><Development role={status.user.role} configurationOnly onReview={()=>{}}/><Card title="本机登录" style={{marginTop:22}}><p>记住当前账号 30 天，服务重启后继续使用。到期、主动退出或清除浏览器 Cookie 后需要重新登录；不保存密码。</p><Button loading={busy} onClick={async()=>{setBusy(true);try{await api('/session/remember','POST');message.success('已记住本机登录 30 天，无需重新输入密码。')}catch(e){fail(e)}finally{setBusy(false)}}}>保持本机登录 30 天</Button></Card><Card title="资料来源" style={{marginTop:22}}><Table rowKey="id" dataSource={sources} pagination={false} columns={[{title:'来源',dataIndex:'name'},{title:'类型',dataIndex:'kind'},{title:'状态',render:(_,r)=>r.enabled?<Badge status="success" text="启用"/>:<Badge status="default" text="已暂停"/>},{title:'最近同步',dataIndex:'last_scan',render:fmtTime},{title:'操作',render:(_,r)=>isAdmin?<Space><Button size="small" onClick={async()=>{try{await api('/sources/'+r.id+'/scan','POST');message.success('已加入同步队列')}catch(e){fail(e)}}}>重新扫描</Button><Popconfirm title={r.enabled?'暂停后，相关证据与指标将不可读。':'重新启用此资料来源？'} onConfirm={async()=>{try{await api('/sources/'+r.id,'PATCH',{enabled:!r.enabled,groups:['team']});setQueryResult(null);setValidation(null);setDocContent(null);await reload()}catch(e){fail(e)}}}><Button size="small" danger={!!r.enabled}>{r.enabled?'暂停':'启用'}</Button></Popconfirm></Space>:null}]} scroll={{x:650}}/></Card>{isAdmin&&<Card title="本机成员" style={{marginTop:22}} extra={<Button icon={<PlusOutlined/>} onClick={()=>setUserOpen(true)}>添加成员</Button>}><Table rowKey="id" dataSource={users} pagination={false} columns={[{title:'用户名',dataIndex:'username'},{title:'角色',dataIndex:'role'},{title:'业务范围',dataIndex:'groups',render:v=>v.join('、')}]} /></Card>}{isAdmin&&<Card title="最近审计记录" style={{marginTop:22}}><Table rowKey="id" size="small" dataSource={audit} pagination={{pageSize:8}} columns={[{title:'时间',dataIndex:'created',render:fmtTime},{title:'操作人',dataIndex:'actor'},{title:'动作',dataIndex:'action'},{title:'对象',dataIndex:'target',render:short}]} scroll={{x:600}}/></Card>}<Alert style={{marginTop:22}} type="info" showIcon title="当前交付边界" description="外部数仓与图谱需要单独配置和验证。Auto Ontology 候选可导入审核；模型连接在设置中管理。Metabase 可采集看板指标定义；OpenMetadata、OCR 和音视频尚未接入。"/></>}
    {page!=='chat'&&<footer className="page-footer">知衡 · 合成数据演示 {status.version}</footer>}
    </WorkspaceFrame>
    </BusinessChatProvider>
    <Modal title={editingDraft?"编辑指标修订":"创建指标修订"} open={draftOpen} onCancel={()=>setDraftOpen(false)} footer={null} width={680} destroyOnHidden><p className="muted">现行版本保持可用。新口径需要通过独立对账与业务审核。</p><Form form={draftForm} layout="vertical" onFinish={saveDraft}><div className="form-two"><Form.Item name="label" label="指标名称" rules={[{required:true}]}><Input/></Form.Item><Form.Item name="owner" label="负责人" rules={[{required:true}]}><Input/></Form.Item></div><Form.Item name="definition" label="业务定义" rules={[{required:true}]}><Input.TextArea rows={3}/></Form.Item><div className="form-two"><Form.Item name="op" label="计算方式"><Select options={[{value:'filtered_count',label:'按方向计数'},{value:'filtered_sum',label:'按方向求和'},{value:'difference',label:'两个指标相减'}]}/></Form.Item><Form.Item name="direction" label="资金方向"><Select allowClear options={[{value:'支付成功',label:'支付成功'},{value:'退款成功',label:'退款成功'}]}/></Form.Item></div><Form.Item noStyle shouldUpdate={(a,b)=>a.op!==b.op}>{({getFieldValue})=>getFieldValue('op')==='difference'?<div className="form-two"><Form.Item name="left" label="被减指标"><Select options={metrics.map(m=>({value:m.metric_id,label:m.definition.label}))}/></Form.Item><Form.Item name="right" label="减去指标"><Select options={metrics.map(m=>({value:m.metric_id,label:m.definition.label}))}/></Form.Item></div>:null}</Form.Item><Form.Item name="reason" label="修改原因" rules={[{required:true}]}><Input.TextArea disabled={editingDraft} rows={2} placeholder="说明为什么需要修改，以及需要审核的事项"/></Form.Item><div className="modal-actions"><Button onClick={()=>setDraftOpen(false)}>取消</Button><Button type="primary" htmlType="submit" loading={busy}>保存草稿</Button></div></Form></Modal>
    <Drawer title={documentChange?'知识更新审核':'指标修订详情'} open={drawer} onClose={()=>setDrawer(false)} width={740}>{change&&<><div className="change-heading">{statusTag(change.state)}<h2>{change.payload.label}</h2><p>{change.reason}</p><small>提交人 {change.actor} · {fmtTime(change.created)}</small></div><Steps size="small" current={change.state==='published'?3:change.state==='approved'?2:['validated','validation_failed','validating'].includes(change.state)?1:0} status={change.state==='validation_failed'?'error':'process'} items={[{title:'草稿'},{title:'对账'},{title:'批准'},{title:'发布'}]} style={{margin:'28px 0'}}/><div className="section-title">与基线版本的差异</div><Table size="small" rowKey="field" pagination={false} dataSource={Object.keys(change.payload).filter(k=>JSON.stringify(change.payload[k])!==JSON.stringify(change.base_definition?.[k])).map(k=>({field:k,before:String(change.base_definition?.[k]??'—'),after:String(change.payload[k]??'—')}))} columns={[{title:'字段',dataIndex:'field'},{title:'原值',dataIndex:'before'},{title:'候选值',dataIndex:'after'}]}/><div className="section-title">候选定义</div><Descriptions bordered column={1} size="small" items={[{key:'definition',label:'业务含义',children:change.payload.definition},{key:'owner',label:'负责人',children:change.payload.owner},{key:'op',label:'计算配置',children:`${change.payload.op} · ${change.payload.direction||`${change.payload.left} − ${change.payload.right}`}`},{key:'base',label:'基线版本',children:<code>{short(change.base_version)}</code>},{key:'hash',label:'修订摘要',children:<code>{short(change.content_hash)}</code>}]}/><Alert style={{margin:'20px 0'}} type="info" showIcon title="影响范围" description="重新验证全部五个资金指标及合计；尚未接入的线上报表影响未知。批准只适用于本次内容与基线。"/>{change.validation&&checksTable(change.validation)}<div className="review-actions"><Space wrap>{!['published','rejected','validating'].includes(change.state)&&<Button icon={<EditOutlined/>} onClick={()=>{setEditingDraft(true);draftForm.resetFields();draftForm.setFieldsValue({...change.payload,reason:change.reason});setDraftOpen(true)}}>编辑草稿</Button>}{['draft','validated','validation_failed'].includes(change.state)&&<Button type="primary" aria-label="运行独立对账" icon={<CheckCircleOutlined/>} loading={busy} onClick={()=>changeAction('validate')}>运行独立对账</Button>}{change.state==='validated'&&canApprove&&<Button type="primary" loading={busy} onClick={()=>changeAction('decision')}>批准此修订</Button>}{change.state==='approved'&&canApprove&&<Popconfirm title="发布新的历史复算版本？" description="现行指针将切换，原版本保留审计记录。" onConfirm={()=>changeAction('publish')}><Button type="primary" loading={busy}>发布新版本</Button></Popconfirm>}{!['published','rejected','validating'].includes(change.state)&&canApprove&&<Button danger onClick={()=>changeAction('decision',false)}>退回</Button>}</Space>{change.state==='published'&&<Alert type="success" title="新版本已生效" description="发布范围为历史复算，不代表生产口径已获批准。"/>}</div></>}{documentChange&&<><h2>来源内容发生变化</h2><p>{documentChange.payload.summary}</p><Tag color="gold">业务含义待确认</Tag><pre className="diff-block">{documentChange.payload.diff}</pre><div className="review-actions"><Space>{canApprove&&[true,false].map(approve=><Button key={String(approve)} type={approve?'primary':'default'} onClick={async()=>{try{await api(`/document-changes/${documentChange.id}/decision`,'POST',{expected_hash:documentChange.payload_hash,approve});setDrawer(false);await reload();message.success(approve?'资料版本已发布。':'已退回。')}catch(e){fail(e)}}}>{approve?'确认并发布资料':'退回'}</Button>)}</Space></div></>}</Drawer>
    <Modal title="登记资料来源" open={sourceOpen} onCancel={()=>setSourceOpen(false)} footer={null}><Form form={sourceForm} layout="vertical" initialValues={{kind:'file'}} onFinish={async v=>{try{await api('/sources','POST',v);setSourceOpen(false);sourceForm.resetFields();await reload();message.success('来源已登记，后台开始解析。')}catch(e){fail(e)}}}><Form.Item name="name" label="来源名称" rules={[{required:true}]}><Input/></Form.Item><Form.Item name="kind" label="来源类型"><Select options={[{value:'file',label:'本地文件'},{value:'directory',label:'指定目录'},{value:'git',label:'Git 已提交内容'}]}/></Form.Item><Form.Item name="root" label="本机绝对路径" rules={[{required:true}]}><Input placeholder="指定授权文件或目录，不会自动扩大范围"/></Form.Item><Button type="primary" htmlType="submit">登记并解析</Button></Form></Modal>
    <Modal title="添加本机成员" open={userOpen} onCancel={()=>setUserOpen(false)} footer={null}><Form form={userForm} layout="vertical" initialValues={{role:'reader'}} onFinish={async v=>{try{await api('/users','POST',v);setUsers(await api('/users'));setUserOpen(false);userForm.resetFields();message.success('成员已创建。')}catch(e){fail(e)}}}><Form.Item name="username" label="用户名" rules={[{required:true}]}><Input/></Form.Item><Form.Item name="password" label="初始密码" rules={[{required:true,min:12}]}><Input.Password/></Form.Item><Form.Item name="role" label="角色"><Select options={[{value:'reader',label:'只读成员'},{value:'reviewer',label:'业务审核人'},{value:'agent',label:'维护 Agent（不可批准）'}]}/></Form.Item><Button type="primary" htmlType="submit">创建成员</Button></Form></Modal>
  </>;
}
createRoot(document.getElementById('root')!).render(
  <WorkspaceAppearance><AntApp><App/></AntApp></WorkspaceAppearance>
);
