import React,{useEffect,useState} from 'react';
import {Alert,Button,Descriptions,Drawer,Input,Popconfirm,Radio,Space,Steps,Table,Tag} from 'antd';

import {entitySwitchImpact,readLiveSnapshot,type LiveSnapshot} from './liveRevisionState';

type Json=Record<string,any>;
const root='/api/semantic/v1';
const labels:Json={draft:'待审发布清单',approved:'发布清单已审核',projecting:'交换与投影中',projected:'投影回读通过',active:'当前生效',superseded:'历史版本',projection_failed:'投影未通过',outcome_unknown:'远端状态待核查'};
const kindLabels:Json={entity:'业务对象',property:'属性',identity:'身份',relation:'关系',lifecycle:'生命周期',rule:'业务规则',action:'动作',metric:'指标',dimension:'维度',concept:'业务规则'};
async function api(path:string,method='GET',body?:Json){
 const response=await fetch(root+path,{method,credentials:'same-origin',headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});
 const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'发布流程请求失败，请刷新后重试。');return data;
}
export {api as releaseApi};

export function SemanticReleaseFlow({open,onClose,role,focusedRevision,onActivated}:{open:boolean;onClose:()=>void;role:string;focusedRevision?:Json|null;onActivated?:()=>void}){
 const [status,setStatus]=useState<Json|null>(null),[items,setItems]=useState<Json[]>([]),[selected,setSelected]=useState<Json|null>(null);
 const [live,setLive]=useState<LiveSnapshot|null>(null);
 const [view,setView]=useState('reviewed'),[search,setSearch]=useState('');
 const [reason,setReason]=useState('核对已审核定义、证据、成熟度和使用范围');const [error,setError]=useState(''),[busy,setBusy]=useState('');
 const canReview=['admin','reviewer'].includes(role);
 async function refresh(){const [s,r,l]=await Promise.all([api('/status'),api('/releases'),api('/ontology/live-revisions').then(readLiveSnapshot).catch(()=>null)]);setStatus(s);setItems(r.items);setLive(l);return s}
 async function select(id:string){const detail=await api('/releases/'+id);setSelected(detail)}
 useEffect(()=>{if(open){setError('');refresh().catch(e=>setError(e.message))}},[open]);
 async function act(name:string,fn:()=>Promise<void>){setBusy(name);setError('');try{await fn()}catch(e:any){setError(e.message||String(e))}finally{setBusy('')}}
 async function prepare(){await act('prepare',async()=>{const r=await api('/releases','POST',{reason});await refresh();await select(r.id)})}
 async function releaseAction(action:'approve'|'project'|'activate'){
  if(!selected)return;
  await act(action,async()=>{
   const body:Json={expected_hash:selected.content_hash,reason};
   if(action==='activate')body.expected_generation=status?.generation||0;
   const result=await api('/releases/'+selected.id+'/'+action,'POST',body);
   if(action==='activate')onActivated?.();
   await refresh();await select(selected.id);
   if(result.error)setError(result.error);
  });
 }
 const state=selected?.state||'';
 const step=state==='active'?4:['projected','superseded'].includes(state)?3:['approved','projecting','projection_failed','outcome_unknown'].includes(state)?2:selected?1:0;
 const focusIncluded=!focusedRevision||!selected||selected.records?.some((r:Json)=>r.governed_revision===focusedRevision.id&&r.governed_hash===focusedRevision.content_hash);
 const complete=selected&&!selected.filtered_by_access&&focusIncluded;
 const records:Json[]=selected?.records||[];
 const impact=selected && !selected.filtered_by_access && live && live.active_release===status?.active_release &&
   live.generation===status?.generation ? entitySwitchImpact(live, records) : null;
 const reviewed=records.filter(r=>r.governed_revision);
 const referenceCount=records.filter(r=>r.maturity!=='confirmed').length;
 const visibleRecords=(view==='reviewed'&&reviewed.length?reviewed:records).filter(r=>!search.trim()||(r.name+' '+r.id).toLowerCase().includes(search.trim().toLowerCase())).slice().sort((a,b)=>Number(b.governed_revision===focusedRevision?.id)-Number(a.governed_revision===focusedRevision?.id));
 return <Drawer title="审核后发布" width="min(760px, 100vw)" open={open} onClose={onClose} destroyOnHidden>
  {error&&<Alert showIcon type="error" title={error} style={{marginBottom:16}}/>}
  {focusedRevision&&<Alert type="info" showIcon style={{marginBottom:16}} title={`从已审核修订继续：${focusedRevision.name}（${focusedRevision.semantic_id}）`} description="发布清单包含当前参考目录、已审核本体修订和符合条件的指标，不只包含这一条；参考项保持参考状态。"/>}
  <Alert type="warning" showIcon style={{marginBottom:16}} title="审核修订不等于上线" description="先固定发布清单，再审核清单、交换并回读隔离图谱，最后由你明确点击激活。只有激活后，知衡问答和查询才切换到新版本；不会执行数仓 SQL、DDL、调度或业务动作。"/>
  <Space style={{marginBottom:12}} wrap>
   <Tag color={status?.active_release?'green':'gold'}>{status?.active_release?`当前生效 ${String(status.active_release).slice(0,16)}`:'尚无生效版本'}</Tag>
   <span>激活代数 {status?.generation??'—'}</span>
   <Button disabled={!!busy} onClick={()=>act('refresh',async()=>{await refresh();if(selected)await select(selected.id)})}>刷新发布状态</Button>
   {canReview&&<Button type="primary" disabled={!!busy||reason.trim().length<5} loading={busy==='prepare'} onClick={prepare}>生成当前已审核内容的发布清单</Button>}
  </Space>
  <Input.TextArea aria-label="发布原因" value={reason} onChange={e=>setReason(e.target.value)} rows={2} maxLength={1000}/>
  <Table<Json> style={{marginTop:14}} size="small" rowKey="id" dataSource={items} pagination={{pageSize:5}} columns={[
   {title:'版本',dataIndex:'id',render:v=><code>{v}</code>},{title:'状态',dataIndex:'state',render:v=><Tag>{labels[v]||v}</Tag>},
   {title:'操作',render:(_,r)=><Button disabled={!!busy} onClick={()=>act('detail',()=>select(r.id))}>查看此清单</Button>}
  ]}/>
  {selected&&<>
   <Descriptions title="当前选中的发布清单" bordered size="small" column={1} items={[
    {key:'id',label:'版本',children:<code>{selected.id}</code>},{key:'hash',label:'固定摘要',children:<code style={{overflowWrap:'anywhere'}}>{selected.content_hash}</code>},
    {key:'count',label:'发布范围',children:`已审核修订 ${reviewed.length} 项 · 参考或缺证 ${referenceCount} 项 · 共 ${records.length} 项`},
   ]}/>
   {state!=='active'&&<Alert type="info" showIcon style={{marginTop:12}} title="整版切换对当前可见治理实体的影响"
     description={impact?<div>{[['切换后新增可见',impact.added],['切换后移出可见清单',impact.removed],['将更换修订',impact.changed]].map(([label,names])=>
       <div key={String(label)}>{label}　{(names as string[]).join('、')||'无'}</div>)}</div>:'当前无法核对完整影响，请刷新发布状态。'}/>}
   {focusedRevision&&focusIncluded&&<Alert style={{marginTop:12}} type="success" showIcon title={`已纳入同一审核修订：${focusedRevision.name}`}/>}
   {!focusIncluded&&<Alert style={{marginTop:12}} type="warning" showIcon title="此清单未包含刚审核的同一修订" description="要发布当前修订，请生成新的发布清单。要回滚版本，请关闭此面板和修订详情，从「修订与审核」的「整版发布」打开旧清单，再选择「回滚并激活此版本」。"/>}
   {selected.filtered_by_access&&<Alert style={{marginTop:12}} type="error" title="清单存在失效或无权访问的定义，请重新准备并核对来源。"/>}
   <Steps style={{margin:'20px 0'}} current={Math.max(0,step)} status={['projection_failed','outcome_unknown'].includes(state)?'error':state==='active'?'finish':undefined} items={[
    {title:'固定清单'},{title:'审核清单'},{title:'投影并回读'},{title:'激活生效'}
   ]}/>
   <Space wrap>
    <Button disabled={!canReview||!complete||!!busy||!['draft','approved'].includes(state)||reason.trim().length<5} loading={busy==='approve'} onClick={()=>releaseAction('approve')}>审核这份发布清单</Button>
    <Button disabled={!canReview||!complete||!!busy||reason.trim().length<5||!['approved','projection_failed','outcome_unknown','projected'].includes(state)} loading={busy==='project'} onClick={()=>releaseAction('project')}>交换并校验隔离图谱</Button>
    <Popconfirm title="激活这个固定语义版本？" description="激活将整份清单切换为当前版本。目标版本中缺少的治理修订会下线，恢复包含它的版本可再次上线。" okText="确认激活" cancelText="返回核对" onConfirm={()=>releaseAction('activate')}>
     <Button type="primary" disabled={!canReview||!complete||!impact||!!busy||reason.trim().length<5||!['projected','superseded'].includes(state)} loading={busy==='activate'}>{state==='superseded'?'回滚并激活此版本':'激活新版本'}</Button>
    </Popconfirm>
   </Space>
   {state==='active'&&focusIncluded&&<Alert style={{marginTop:14}} type="success" showIcon title="新版本已生效" description={`当前版本 ${selected.id}，激活代数 ${status?.generation}。可在上方确认当前版本。`}/>}
   {selected.error&&<Alert style={{marginTop:14}} type="error" showIcon title={selected.error}/>}
   {selected.projection&&<Alert style={{marginTop:14}} type={selected.projection.verified?'success':'error'} showIcon title={`SPG 隔离项目 ${selected.projection.project_id} · 节点 ${selected.projection.node_count} · 关系 ${selected.projection.edge_count} · 完整回读${selected.projection.verified?'通过':'未通过'}`}/>}
   <Space wrap style={{marginTop:14}}>
    <Radio.Group aria-label="发布清单范围" value={reviewed.length?view:'all'} onChange={e=>setView(e.target.value)} optionType="button" options={[{value:'reviewed',label:`已审核修订（${reviewed.length}）`,disabled:!reviewed.length},{value:'all',label:`全部定义（${records.length}）`}]}/>
    <Input.Search aria-label="筛选发布清单" placeholder="按名称或语义 ID 筛选" value={search} onChange={e=>setSearch(e.target.value)} allowClear/>
   </Space>
   <Table<Json> style={{marginTop:14}} size="small" rowKey="id" dataSource={visibleRecords} pagination={{pageSize:8}} expandable={{expandedRowRender:r=><><p>语义 ID：<code>{r.id}</code> · 来源证据 {r.evidence?.length||0} 项</p><pre className="fine-definition" style={{whiteSpace:'pre-wrap'}}>{typeof r.definition==='string'?r.definition:JSON.stringify(r.definition,null,2)}</pre></>}} columns={[
    {title:'定义',dataIndex:'name'},{title:'类型',dataIndex:'kind',render:v=>kindLabels[v]||v},{title:'成熟度',dataIndex:'maturity',render:v=>v==='confirmed'?'已确认':v==='reference'?'参考，待核实':v||'—'}
   ]}/>
  </>}
 </Drawer>;
}
