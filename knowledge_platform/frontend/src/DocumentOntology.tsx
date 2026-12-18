import React,{useEffect,useState} from 'react';
import {Alert,Button,Card,Descriptions,Space,Table,Tag,Modal} from 'antd';
type Json=Record<string,any>;
const states:Json={queued:'排队中',awaiting_model:'等待配置模型',running:'正在提取',succeeded:'提取完成',blocked:'校验阻断',failed:'失败',obsolete:'版本或权限已变化'};
const kinds:Json={entity:'业务对象',metric:'指标',property:'属性',relation:'关系',rule:'规则',action:'动作'};
async function request(path:string,body?:Json){const r=await fetch('/api'+path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});const d=await r.json();if(!r.ok)throw Error(d.detail||'操作失败');return d}
export function DocumentOntology({doc,revision,role,onReview,onPublished}:{doc:Json,revision:string,role:string,onReview:(batch?:string)=>void,onPublished?:()=>void}){
 const [data,setData]=useState<Json|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const [proposal,setProposal]=useState<Json|null>(null);
 const canWrite=['admin','reviewer'].includes(role);
 async function refresh(){try{setData(await request('/knowledge/'+doc.id+'/ontology'));setError('')}catch(e:any){setError(e.message)}}
 useEffect(()=>{setData(null);refresh();const t=setInterval(refresh,4000);return()=>clearInterval(t)},[doc.id]);
 const run=data?.runs?.find((r:Json)=>r.revision_id===revision);
 async function action(path:string,body:Json){setBusy(true);try{await request(path,body);await refresh()}catch(e:any){setError(e.message)}finally{setBusy(false)}}
 return <Card size="small" title="文档本体提取" style={{margin:'16px 0'}}>
  <p>本卡只在人工读完原文后使用。它把候选登记为待审核，不能直接发布、查询或改动数仓。</p>
  {error&&<Alert type="error" title={error} showIcon/>}
  <Space wrap>{canWrite&&<Button type="primary" loading={busy} disabled={!revision||revision!==doc.latest_revision} onClick={()=>action('/knowledge/'+doc.id+'/ontology',{revision_id:revision})}>生成本体候选（人工审核）</Button>}{canWrite&&doc.proposal_id&&<Button disabled={busy} onClick={async()=>{setBusy(true);try{setProposal(await request('/document-changes/'+doc.proposal_id))}catch(e:any){setError(e.message)}finally{setBusy(false)}}}>审核原文修订</Button>}<Button onClick={()=>onReview(run?.batch_id)}>{run?.batch_id?'查看本批实体总览':'前往候选与审核'}</Button></Space>
  <p>自动提取默认关闭。仅最新版本可以生成候选；新版本需先完成来源扫描。</p>
  {run?<><Tag color={run.state==='succeeded'?'green':['failed','blocked','obsolete'].includes(run.state)?'red':'gold'}>{states[run.state]||run.state}</Tag><span>版本：{run.revision_id}</span>
   {run.state==='awaiting_model'&&<Alert type="warning" title="请先在需求开发中配置模型 Key"/>}
   {run.error&&<Alert type="warning" title={run.error} style={{marginTop:8}}/>}
   {canWrite&&['failed','blocked'].includes(run.state)&&<Button loading={busy} style={{marginTop:8}} onClick={()=>action('/document-ontology/runs/'+run.id+'/retry',{})}>显式重试</Button>}
   {run.result&&<><p>模型：{run.result.receipt.model} · 回执：{run.result.receipt.response_id||'未提供'} · 候选 {run.result.items.length} 条</p>
    <Alert type="info" title="可在本批实体总览中对照抽取结果和引用原文。"/>
    <Table<Json> style={{marginTop:8}} size="small" rowKey={(_,i)=>String(i)} dataSource={run.result.items} pagination={{pageSize:8,showSizeChanger:false}} scroll={{x:760}} expandable={{expandedRowRender:(item)=><div className="candidate-expanded"><Descriptions size="small" column={1} items={[
      ['定义或说明',item.payload.description||'来源未给出，待人工补充'],
      ['字段或公式',item.payload.source_field||item.payload.formula||item.payload.expression||'未识别'],
      ['关系',item.payload.subject_id&&item.payload.target_id?`${item.payload.subject_id} → ${item.payload.target_id}（${item.payload.predicate||'关系待命名'}）`:'不适用'],
      ['核对结果',item.check.reason||item.check.status]
    ].map(([label,value])=>({key:String(label),label:String(label),children:String(value)}))}/><div className="candidate-expanded-evidence"><b>原文引用</b>{item.refs.map((ref:Json,j:number)=><blockquote key={j}>“{ref.quote}” · {ref.locator}<br/><small>修订 {ref.revision_id} · 文件 SHA-256：{ref.sha256} · 引文 SHA-256：{ref.quote_sha256}</small></blockquote>)}</div></div>}} columns={[{title:'候选',render:(_,item)=><><b>{kinds[item.payload.kind]||item.payload.kind} · {item.payload.name}</b><div className="muted">{item.payload.description||'来源未给出说明，展开查看字段和证据。'}</div></>},{title:'关系 / 归属',render:(_,item)=>item.payload.subject_id?<span>{item.payload.subject_id}{item.payload.target_id&&` → ${item.payload.target_id}（${item.payload.predicate||'关系待命名'}）`}</span>:'—'},{title:'核对状态',render:(_,item)=><Tag color={item.check.status==='conflict'?'red':item.check.status==='unknown'?'gold':'blue'}>{item.check.status}</Tag>},{title:'原文依据',render:(_,item)=><details><summary>查看引用</summary>{item.refs.map((ref:Json,j:number)=><blockquote key={j}>“{ref.quote}”<br/>{ref.locator} · 修订 {ref.revision_id}<br/><small>文件 SHA-256：{ref.sha256}；引文 SHA-256：{ref.quote_sha256}</small></blockquote>)}</details>}]} />
    {!!run.result.uncertainties.length&&<p>待核实：{run.result.uncertainties.join('；')}</p>}
    {!!run.result.impact?.candidates?.length&&<p>此版本影响 {run.result.impact.candidates.length} 条旧版本候选；旧候选须重新核验。</p>}</>}
  </>:<p>当前版本尚无提取任务。</p>}
  <Modal title="核对并发布原文修订" open={!!proposal} width={850} onCancel={()=>setProposal(null)} confirmLoading={busy} okText="发布此原文版本" onOk={async()=>{if(!proposal)return;setBusy(true);try{await request('/document-changes/'+proposal.id+'/decision',{expected_hash:proposal.payload_hash,approve:true});setProposal(null);await refresh();onPublished?.()}catch(e:any){setError(e.message)}finally{setBusy(false)}}}><p>发布的是原文修订，不会批准本体候选或执行业务动作。来源变化会拒绝本次审核。</p>{proposal&&<><p>来源：{proposal.source_key} · 修订：{proposal.revision_id}</p><pre className="fine-definition">{JSON.stringify(proposal.payload,null,2)}</pre></>}</Modal>
 </Card>
}
