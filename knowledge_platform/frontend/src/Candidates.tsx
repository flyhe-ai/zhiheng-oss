import React,{useEffect,useRef,useState} from 'react';
import {Alert,Button,Card,Form,Input,Modal,Select,Space,Spin,Table,Tag} from 'antd';
import {CandidateSourceResults,SourcePicker} from './CandidateSourceResults';
import {filterCandidates} from './reviewListFilters';
import {isMetricProof, MetricHandoffEvidence, type MetricHandoff} from './MetricHandoffEvidence';
import {useWorkbenchRead} from './MetricWorkbenchApi';
import {governanceHash} from './MetricWorkbenchModel';
import './candidate-source-results.css';
type Json=Record<string,any>;
function Evidence({items}:{items:Json[]}){return <details style={{overflowWrap:'anywhere'}}><summary>查看版本依据</summary>{items.map((e,i)=><p key={i}>{e.path||e.source_name}<br/>{e.locator}<br/><code>SHA-256：{e.sha256}</code></p>)}</details>}

async function api(path:string,body?:Json){const r=await fetch('/api/ontology/candidates'+path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'输入无效，请核查必填字段。');return d}
const labels:Record<string,string>={term:'业务术语',column_attribute:'属性映射',sql_attribute:'SQL 属性',foreign_keys:'外键声明',joins:'表关联',semantic_fk:'语义关联',custom_analysis:'分析定义',doc_entity:'文档 · 业务对象',doc_metric:'文档 · 指标',doc_property:'文档 · 属性',doc_relation:'文档 · 关系',doc_rule:'文档 · 规则',doc_action:'文档 · 动作'};
type CandidateProps = {role:string; initialBatch?:string};
export function Candidates(props:CandidateProps){
 return <CandidateList key={JSON.stringify([props.role,props.initialBatch])} {...props}/>;
}

function CandidateList({role,initialBatch}:CandidateProps){
 const [items,setItems]=useState<Json[]>([]),[error,setError]=useState(''),[selected,setSelected]=useState<Json|null>(null);
 const [discovery,setDiscovery]=useState<Json|null>(null),[discovering,setDiscovering]=useState(false),[discoveryError,setDiscoveryError]=useState('');
 const [loading,setLoading]=useState(true),[batch,setBatch]=useState(initialBatch);
 const [query,setQuery]=useState(''),[state,setState]=useState(''),[page,setPage]=useState(1);
 const [allBatches,setAllBatches]=useState(false);
 const loadTicket=useRef(0);
 async function refresh(){
   const ticket=++loadTicket.current;
   setLoading(true);setError('');setItems([]);setSelected(null);
   try{
     const data=await api('');
     if(!Array.isArray(data?.items))throw new Error('候选列表格式有误。');
     if(ticket===loadTicket.current)setItems(data.items.filter((row:Json)=>row.evidence_status!=='stale'));
   }catch(e){if(ticket===loadTicket.current)setError(e instanceof Error?e.message:'无法读取候选列表');}
   finally{if(ticket===loadTicket.current)setLoading(false);}
 }
 useEffect(()=>{void refresh();return ()=>{++loadTicket.current}},[]);
 const batches=new Map<string,Json[]>();
 for(const item of items){
   const records=batches.get(item.batch_id);
   if(records)records.push(item);else batches.set(item.batch_id,[item]);
 }
 const activeBatch=batch??items[0]?.batch_id;
 const visibleItems=batches.get(activeBatch)||[];
 const records=allBatches?items:visibleItems;
 const filtered=filterCandidates(records,query,state);
 function clearFilters(){setQuery('');setState('');setPage(1)}
 function chooseBatch(id:string){setBatch(id);setAllBatches(false);clearFilters();}
 return <div className="onto-workspace"><div className="page-heading"><div><h1>本体候选与审核</h1><p>按来源查看提取到的指标、计算口径和业务实体。</p></div></div>
  <Card title="采集结果" extra={<Button loading={loading} onClick={()=>void refresh()}>刷新候选列表</Button>}>
    {error?<Alert type="error" showIcon title="候选列表读取失败" description={error} action={<Button aria-label="重试" onClick={()=>void refresh()}>重试</Button>}/>:
     loading?<div role="status"><Spin size="small"/> <span>正在读取候选…</span></div>:<>
       {batches.size>0&&<><label className="candidate-source-caption">来源文档与批次</label><SourcePicker batches={batches} value={batches.has(activeBatch)?activeBatch:undefined} onChange={chooseBatch}/></>}
       {visibleItems.length?<CandidateSourceResults key={activeBatch} rows={visibleItems} role={role} review={setSelected}/>:<p>{batch?'该批次没有当前可见的候选。':'当前没有可见的采集结果。'}</p>}
     </>}
  </Card>
  <details className="candidate-secondary"><summary>其他工具 · 本地 GMV 口径盘点</summary>
  <Card title="本地 GMV 口径盘点" style={{marginTop:18}} extra={<Button loading={discovering} onClick={async()=>{setDiscovering(true);setDiscovery(null);setDiscoveryError('');try{const r=await fetch('/api/ontology/gmv-discovery');const d=await r.json();if(!r.ok)throw new Error(d.detail||'盘点失败');setDiscovery(d)}catch(e:any){setDiscoveryError(e.message)}finally{setDiscovering(false)}}}>盘点已有 GMV 定义</Button>}>
   {discoveryError&&<Alert type="error" title={discoveryError}/>}
   {discovery?<><p>对照基线：{discovery.baseline.label} · {discovery.baseline.table} · {discovery.baseline.measure}；{discovery.baseline.event_time} 归日</p><Evidence items={discovery.baseline.evidence}/><Alert type="info" title="这些是不同用途的指标变体" description={discovery.scope}/>
    <Table<Json> style={{marginTop:12}} size="small" rowKey="id" dataSource={discovery.items} pagination={{pageSize:8}} scroll={{x:1400}} columns={[{title:'指标变体',width:210,render:(_,r)=><><b>{r.label}</b><div>{r.id}</div></>},{title:'来源表 / 金额字段',width:330,render:(_,r)=><><div>{r.table||'待映射'}</div><code>{r.measure||'待映射'}</code></>},{title:'时间 / 粒度',width:160,render:(_,r)=><>{r.event_time||'待核实'}<div>{r.grain||'待核实'}</div></>},{title:'过滤条件',width:270,render:(_,r)=>(r.filters||[]).join('；')||'未登记'},{title:'与基线不同',width:130,render:(_,r)=>r.differences.map((key:string)=>({table:'表',measure:'金额字段',event_time:'时间',grain:'粒度',filters:'过滤'} as Json)[key]||key).join('、')||'未发现结构差异'},{title:'来源依据',width:300,render:(_,r)=><Evidence items={[r.evidence,...r.filter_evidence]}/>}]}/>
   </>:<p>读取现有语义文件，查看 GMV 相关定义与适用范围。</p>}
  </Card>
  </details>
  {!loading&&!error&&<Card title={(allBatches?'全部可见候选记录':'本批候选记录')+' · '+filtered.length} style={{marginTop:18}}>
   <div className="governance-list-filters">
    <Input allowClear aria-label="搜索候选记录" placeholder="名称、ID、来源或版本" value={query} onChange={e=>{setQuery(e.target.value);setPage(1)}}/>
    <Select aria-label="候选检索范围" value={allBatches?'all':'batch'} onChange={value=>{setAllBatches(value==='all');setPage(1)}}
      options={[{value:'batch',label:'当前批次'},{value:'all',label:'全部可见批次'}]}/>
    <Select aria-label="候选审核状态" value={state} onChange={value=>{setState(value);setPage(1)}}
      options={[{value:'',label:'全部审核状态'},{value:'pending',label:'待审核'},{value:'approved',label:'已审核 · 未发布'},{value:'rejected',label:'已退回'}]}/>
    <Button disabled={!query&&!state} onClick={clearFilters}>清空筛选</Button>
   </div>
   <Table<Json> rowKey="id" dataSource={filtered} locale={{emptyText:records.length?'没有匹配的候选，可清空筛选。':'当前范围没有可见候选。'}}
    pagination={{current:Math.min(page,Math.max(1,Math.ceil(filtered.length/10))),onChange:setPage,pageSize:10,showSizeChanger:false}} scroll={{x:720}} columns={[{title:'候选名称',render:(_,r)=>r.payload.name||r.semantic_id},{title:'类别',dataIndex:'kind',render:v=>labels[v]||v},{title:'状态',dataIndex:'state',render:v=><Tag color={v==='approved'?'green':v==='rejected'?'red':'gold'}>{({pending:'待审核',approved:'已审核 · 未发布',rejected:'已退回'} as Json)[v]}</Tag>},{title:'证据状态',render:(_,r)=>r.evidence_status==='stale'?<Tag color="red">已过期</Tag>:r.evidence.check?<Tag color={r.evidence.check.status==='conflict'?'red':'blue'}>{r.evidence.check.status}</Tag>:'—'},{title:'来源版本',render:(_,r)=><>{allBatches&&<div>{r.source_document_name||r.evidence.source_name}</div>}{r.evidence.source_revision}</>},{title:'操作',render:(_,r)=><Button onClick={()=>setSelected(r)}>查看依据</Button>}]}/></Card>}
  {selected&&<CandidateReview key={selected.id} selected={selected} role={role} onClose={()=>setSelected(null)} reloadList={()=>void refresh()}/>}
 </div>;
}

function CandidateReview({selected,role,onClose,reloadList}:{
 selected:Json;role:string;onClose:()=>void;reloadList:()=>void;
}){
 const [form]=Form.useForm(),[busy,setBusy]=useState(false),[decisionError,setDecisionError]=useState('');
 const [comparison,setComparison]=useState<Json|null>(null),[comparing,setComparing]=useState(false),[comparisonError,setComparisonError]=useState('');
 const submitting=useRef(false);
 const applies=selected.kind==='doc_metric' && selected.source_document_name==='card-9004.json';
 const preview=useWorkbenchRead<MetricHandoff>(applies ? '/api/ontology/candidates/'+encodeURIComponent(selected.id)+'/metric-handoff' : null);
 const [receipt,setReceipt]=useState<{handoff?:MetricHandoff; reason:string; note:string}|null>(null);
 const handoff=receipt?.handoff ?? preview.data;
 const revision=selected.evidence.revision_id || selected.evidence.source_revision;
 const proof=isMetricProof(handoff?.proof) && (!revision || handoff.proof.revision_id===revision) ? handoff.proof : null;
 const linked=handoff?.status==='linked';
 const destination=linked && handoff.topic_id && handoff.item_id ? governanceHash(handoff.topic_id,handoff.item_id) : null;
 const reviewer=['admin','reviewer'].includes(role);
 const canReview=reviewer && selected.state==='pending' && !receipt && !linked;
 const check=selected.evidence.check;
 const blocked=selected.evidence_status==='stale'||['conflict','unknown'].includes(check?.status)
   || (applies && (handoff?.status!=='ready' || !proof));
 function handoffNotice(){
   if(preview.error)return preview.error;
   if(handoff?.status==='unavailable')return handoff.reason || '当前修订缺少指标计算依据。';
   if(handoff?.status==='ready' && !proof)return '同版指标计算依据不完整，请重新读取。';
   if(reviewer && (receipt || linked || selected.state==='approved') && !destination)return '尚未取得治理来源入口，请重新读取。';
   if(!handoff || !['ready','linked'].includes(handoff.status))return '未取得有效的指标治理状态。';
   return '';
 }
 async function compare(){
   setComparing(true);setComparison(null);setComparisonError('');
   try{
     const result=await api('/'+encodeURIComponent(selected.id)+'/comparison');
     if(result.candidate?.id!==selected.id || result.candidate.content_hash!==selected.content_hash)throw new Error('比对返回的候选版本与所选记录不一致。');
     setComparison(result);
   }catch(e){setComparisonError(e instanceof Error?e.message:'比对读取失败');}
   finally{setComparing(false);}
 }
 async function decide(values:Json){
   const approve=values.approve==='yes';
   if(!canReview||submitting.current||!['yes','no'].includes(values.approve)||(approve&&blocked))return;
   submitting.current=true;setBusy(true);setDecisionError('');
   try{
     const result=await api('/'+encodeURIComponent(selected.id)+'/decision',{...values,approve,expected_hash:selected.content_hash});
     if(applies && approve){
       const saved:MetricHandoff|undefined=result.metric_handoff;
       const hasDestination=saved?.status==='linked' && saved.topic_id && saved.item_id;
       setReceipt({handoff:hasDestination ? saved : undefined,reason:values.reason,note:values.evidence_note});
       if(!hasDestination)preview.retry();
     }else reloadList();
   }catch(e){setDecisionError(e instanceof Error?e.message:'候选审核失败');}
   finally{submitting.current=false;setBusy(false);}
 }
 const notice=applies && !preview.loading ? handoffNotice() : '';
 return <Modal className="ontology-candidate-modal" title="候选定义与依据" open onCancel={receipt ? reloadList : onClose} closable={!busy} keyboard={!busy} maskClosable={!busy} footer={null} width={800} styles={{body:{maxHeight:'72vh',overflowY:'auto'}}}>
   {decisionError&&<Alert type="error" showIcon title={decisionError} action={<Button onClick={reloadList}>重新读取候选</Button>}/>}
   <div><Tag>{labels[selected.kind]||selected.kind}</Tag><strong>{selected.payload.name||selected.semantic_id}</strong><p>候选编号　<code>{selected.id}</code></p><p>来源：{selected.evidence.source_name} · {selected.evidence.source_revision}</p><p><code>{selected.evidence.locator}</code></p><details><summary>查看原始候选与文档摘要</summary><pre className="fine-definition">{JSON.stringify(selected.payload,null,2)}</pre><p style={{overflowWrap:'anywhere'}}>文档摘要：{selected.evidence.sha256}</p></details><Alert style={{marginTop:12}} type="warning" title="导入文档是出处，不等同于业务规则已验证" description="金额、粒度、时间和关联规则需独立核实；当前候选不能执行 SQL。"/>
    {selected.evidence.refs&&<div style={{margin:'16px 0'}}><Alert type={selected.evidence_status==='stale'||['conflict','unknown'].includes(check?.status)?'error':'info'} title={selected.evidence_status==='stale'?'文档或指标基线已过期，禁止批准':check?.message||'请核对原文依据'}/>{check?.baseline!==undefined&&<p>文档值：{String(check.candidate)}；指标基线值：{String(check.baseline)}</p>}{check?.baseline_evidence&&<Evidence items={check.baseline_evidence}/>} {selected.evidence.refs.map((ref:Json,i:number)=><blockquote key={i}>“{ref.quote}”<br/>{ref.locator} · 修订 {ref.revision_id}<br/><small>文件 SHA-256：{ref.sha256}；引文 SHA-256：{ref.quote_sha256}</small></blockquote>)}</div>}
    {selected.kind==='sql_attribute'&&['gmv','电商gmv'].includes(String(selected.payload.name||'').trim().toLowerCase())&&<div style={{margin:'16px 0'}}>
     <Button loading={comparing} onClick={()=>void compare()}>比对 GMV 口径</Button>
     {comparisonError&&<Alert style={{marginTop:12}} type="error" title={comparisonError}/>}
     {comparison&&<div style={{marginTop:16}}>
      <Alert type="warning" title={comparison.checks.some((c:Json)=>c.status==='conflict')?'发现口径冲突：'+comparison.checks.filter((c:Json)=>c.status==='conflict').map((c:Json)=>c.label).join('、'):'候选需人工核验，未发布'} description={comparison.scope}/>
      <Table<Json> style={{marginTop:12}} size="small" rowKey="key" pagination={false} scroll={{x:580}} dataSource={comparison.checks} columns={[{title:'核查项',dataIndex:'label'},{title:'知衡当前定义',dataIndex:'baseline'},{title:'导入候选',dataIndex:'candidate'},{title:'结论',dataIndex:'status',render:v=><Tag color={v==='match'?'green':v==='conflict'?'red':'gold'}>{({match:'一致',conflict:'冲突',unknown:'待核实'} as Json)[v]}</Tag>}]}/>
      <p>候选出处：{comparison.candidate.evidence.source_name} · {comparison.candidate.evidence.source_revision} · {comparison.candidate.evidence.locator}</p>
      <Evidence items={[comparison.candidate.evidence,...comparison.baseline.evidence]}/><p>知衡依据：{comparison.baseline.evidence.map((e:Json)=>e.path+' / '+e.locator).join('；')}</p>
     </div>}
    </div>}
    {applies && <>
      {preview.loading && <p role="status">正在读取指标计算依据…</p>}
      {notice && <Alert type="warning" showIcon title={notice} action={<Button onClick={preview.retry}>重读指标依据</Button>}/>}
      {proof && handoff?.status!=='unavailable' && <MetricHandoffEvidence proof={proof}/>}
      {destination && reviewer && <Alert type="success" title="已接入指标治理" description={
        <a href={destination}>查看治理来源{handoff?.topic_name ? ' · '+handoff.topic_name : ''}</a>}/>}
    </>}
    {canReview?<Form form={form} layout="vertical" onFinish={decide}>
     <Form.Item name="reason" label="审核结论与原因" rules={[{required:true,whitespace:true}]}><Input/></Form.Item><Form.Item name="evidence_note" label="核验依据与范围" rules={[{required:true,whitespace:true}]}><Input.TextArea rows={3}/></Form.Item><Space><Button type="primary" loading={busy} disabled={blocked} onClick={()=>{form.setFieldValue('approve','yes');form.submit()}}>{applies?'批准并接入指标治理':'批准为待发布候选'}</Button><Button danger loading={busy} onClick={()=>{form.setFieldValue('approve','no');form.submit()}}>退回候选</Button></Space><Form.Item name="approve" hidden><Input/></Form.Item>
    </Form>:<><p>{receipt||linked||selected.state==='approved'?'已审核 · 未发布':selected.state==='rejected'?'已退回':'当前身份只能查看候选。'}</p>
     {(receipt?.reason || selected.decision_reason)&&<p>审核原因　{receipt?.reason || selected.decision_reason}</p>}
     {(receipt?.note || selected.decision_note)&&<p>核验依据　{receipt?.note || selected.decision_note}</p>}</>}
   </div>
  </Modal>;
}
