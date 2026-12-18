import React, {useEffect, useMemo, useRef, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Input, Pagination, Segmented, Space, Spin, Table, Tabs, Tag} from 'antd';
import type {GlobalToken} from 'antd';
import {Graph} from '@antv/g6';
import {useGraphColors} from './useGraphColors';
export {useGraphColors} from './useGraphColors';
import './ontology.css';
import {FineOntology} from './FineOntology';
import {getLive} from './PublishedDefinition';
import type {LiveSnapshot} from './liveRevisionState';
import {Candidates} from './Candidates';
import {GovernedModelsPanel} from './GovernedModelsPanel';
import {ReleaseHistory} from './ReleaseHistory';

type Json = Record<string, any>;
function modelNodeFills(t: GlobalToken) {
 return {type:t.cyan2, entity:t.cyan2, property:t.geekblue2, dimension:t.geekblue2,
  action:t.gold2, concept:t.gold2, metric:t.purple2, business:t.blue2};
}

const assetLabels:Record<string,string>={entity:'实体',concept:'业务概念',dimension:'分析维度',metric:'指标'};
const mapping:Record<string,string>={unmapped:'待映射',reference:'契约参考',source_declared:'来源已登记'};
export function Evidence({items}:{items:Json[]}){
 return <div className="onto-evidence">{items.map((e,i)=><details key={e.path+i}><summary><b>{e.locator}</b><code>{e.path}</code><small>来源摘要 {e.sha256.slice(0,16)}</small></summary><pre>{e.excerpt}</pre></details>)}</div>;
}
export function ModelCanvas({nodes,edges,onSelect,fixed,caption}:{nodes:Json[],edges:Json[],onSelect:(item:Json)=>void,fixed:boolean,caption?:string}){
 const ref=useRef<HTMLDivElement>(null),handler=useRef(onSelect);
 handler.current=onSelect;
 const [busy,setBusy]=useState(true),[error,setError]=useState('');
 const {instance,colors}=useGraphColors(modelNodeFills,setError);
 useEffect(()=>{
  if(!ref.current)return;
  setBusy(true);setError('');
  const positions:Record<string,number[]>={order:[120,95],shop:[430,65],payment:[740,170],aftersale:[120,365],refund:[430,335],funder:[740,420]};
  const graph=new Graph({container:ref.current,height:510,autoFit:'view',padding:40,animation:false,
   data:{nodes:nodes.map(n=>({id:n.id,data:n,...(fixed?{style:{x:positions[n.id][0],y:positions[n.id][1]}}:{})})),edges:edges.map(e=>({id:e.id,source:e.source,target:e.target,data:e}))},
   ...(fixed?{}:{layout:{type:'dagre',rankdir:'LR',nodesep:20,ranksep:110}}),
   node:{type:'rect',style:{...colors.node,size:[165,64],radius:12,lineWidth:1.5,
    labelText:(d:any)=>d.data.label,labelPlacement:'center',labelFontSize:14,labelWordWrap:true,labelMaxWidth:148,labelMaxLines:2}},
   edge:{type:fixed?'line':'polyline',style:{...colors.edge,endArrow:true,lineDash:(d:any)=>d.data?.status==='live'?[]:[5,3],labelText:(d:any)=>d.data.label,labelFontSize:11,labelBackground:true}},
   behaviors:['drag-canvas','zoom-canvas','drag-element']});
  instance.current=graph;
  graph.on('node:click',(e:any)=>{const found=nodes.find(n=>n.id===e.target.id);if(found)handler.current(found)});
  graph.on('edge:click',(e:any)=>{const found=edges.find(n=>n.id===e.target.id);if(found)handler.current(found)});
  let alive=true;
  graph.render().then(()=>{if(alive)setBusy(false)}).catch(()=>{if(alive){setBusy(false);setError('图形不可用，请使用下方对象与关系列表。')}});
  const observer=new ResizeObserver(()=>{if(ref.current&&!graph.destroyed){graph.setSize(ref.current.clientWidth,510);graph.fitView().catch(()=>{})}});
  observer.observe(ref.current);
  return()=>{alive=false;observer.disconnect();instance.current=null;graph.destroy()};
 },[nodes,edges,fixed]);
 return <><div className="onto-legend">{Array.from(new Set(nodes.map(n=>n.kind))).map(kind=><span key={kind}><i style={{background:colors.swatch(kind)}}/>{({type:'业务对象',property:'属性',action:'动作',entity:'语义实体',business:'跨系统业务身份',concept:'规则',dimension:'维度',metric:'指标',table:'数据表',source:'来源文档',review:'审核记录',join:'关联规则'} as Record<string,string>)[kind]||kind}</span>)}<Button size="small" onClick={()=>instance.current?.fitView()}>适应画布</Button></div>{error&&<Alert type="warning" title={error}/>}<div className="onto-canvas" ref={ref} role="img" aria-label="业务本体类型图" aria-busy={busy}/><p className="onto-muted">{caption||'点击节点或连线查看详情；拖动、缩放探索。虚线关系待确认，不代表实际业务记录。'}</p></>;
}
type ModelPageProps={role:string; onQuery:(id:string)=>void; onOpenGovernance:()=>void; onOpenRevision?:(id:string)=>void; releaseEpoch?:number; focusSemanticId?:string};
function OntologyModel({onQuery,onOpenGovernance,onOpenRevision,role,releaseEpoch=0,focusSemanticId}:ModelPageProps){
 const [model,setModel]=useState<Json|null>(null),[error,setError]=useState('');
 const [live,setLive]=useState<LiveSnapshot|null>(null),[liveError,setLiveError]=useState('');
 const [refreshIndex,setRefreshIndex]=useState(0),[loading,setLoading]=useState(true);
 const [view,setView]=useState('fine');
 const [chosenReference,setTypeId]=useState('order'),[layer,setLayer]=useState('relations'),[selection,setSelection]=useState<Json|null>(null);
 const [tab,setTab]=useState('properties'),[search,setSearch]=useState(''),[propertyPage,setPropertyPage]=useState(1);
 useEffect(()=>{
  let active=true;
  setError('');setLiveError('');setModel(null);setLive(null);setLoading(true);
  setSelection(null);setPropertyPage(1);
  const reference=async()=>{
   const response=await fetch('/api/ontology/model',{credentials:'same-origin'});
   const data=await response.json();
   if(!response.ok)throw new Error(data.detail||'读取来源参考模型失败');
   if(active)setModel(data);
  };
  Promise.all([
   reference().catch(e=>{if(active)setError(e.message)}),
   getLive().then(result=>{if(active)setLive(result)}).catch(e=>{if(active)setLiveError(e.message)})
  ]).finally(()=>{if(active)setLoading(false)});
  return ()=>{active=false};
 },[role,releaseEpoch,refreshIndex]);
 const term=search.trim().toLowerCase();
 const matches=(values:string[])=>values.some(value=>value?.toLowerCase().includes(term));
 const referenceMatches:Json[]=(model?.types||[]).filter((t:Json)=>matches([t.id,t.label,t.kind]));
 const selected=referenceMatches.find(t=>t.id===chosenReference)||referenceMatches[0];
 const typeId=selected?.id;
 const relations=model?.relations.filter((r:Json)=>r.source===typeId||r.target===typeId)||[];
 const actions=model?.actions.filter((a:Json)=>a.subjects.includes(typeId))||[];
 const graph=useMemo(()=>{
  if(!model||!selected)return {nodes:[],edges:[]};
  const typeNode=(t:Json)=>({id:t.id,label:t.label,kind:'type'});
  if(layer==='relations')return {nodes:model.types.map(typeNode),edges:model.relations.map((r:Json)=>({...r,kind:'relation'}))};
  const list=layer==='properties'?selected.properties.slice((propertyPage-1)*6,propertyPage*6):model.actions.filter((a:Json)=>a.subjects.includes(typeId));
  return {nodes:[typeNode(selected),...list.map((x:Json)=>({id:layer+':'+x.id,label:x.label,kind:layer==='properties'?'property':'action',detail:x}))],
   edges:list.map((x:Json)=>({id:'link:'+x.id,source:typeId,target:layer+':'+x.id,label:layer==='properties'?'具有属性':'可用动作定义',kind:layer==='properties'?'property':'action',detail:x}))};
 },[model,typeId,layer,propertyPage]);
 function chooseType(id:string){setPropertyPage(1);setTypeId(id);setSelection(null);setTab('properties')}
 function choose(item:Json){
  if(item.kind==='type'){setSearch('');chooseType(item.id);return}
  if(item.kind==='relation'&&item.source!==typeId&&item.target!==typeId){setSearch('');setTypeId(item.source);setPropertyPage(1)}
  setSelection(item);
  setTab(item.kind==='relation'?'relations':item.kind==='action'?'actions':'properties');
 }
 const name=(id:string)=>model?.types.find((t:Json)=>t.id===id)?.label||id;
 return <div className="onto-workspace">
  <div className="page-heading"><h1>对象与建模</h1><Space wrap>{['admin','reviewer'].includes(role)&&<Button onClick={onOpenGovernance}>手工整理本体</Button>}<Button onClick={()=>setRefreshIndex(n=>n+1)} loading={loading}>刷新本体</Button></Space></div>
  {error&&<Alert type="warning" title="来源参考模型读取失败" description={error} showIcon/>}
  {view==='fine'&&liveError&&<Alert type="warning" title="上线状态读取失败" description={liveError} showIcon/>}
  <Segmented className="onto-view-switch" value={view} onChange={v=>setView(String(v))} options={[{value:'fine',label:'语义目录'},{value:'core',label:'核心对象概览'}]}/>
  {view==='fine' ? <>
   {live&&<p className="onto-muted">激活代数 {live.generation} · 可见上线修订 {live.items.length} 项</p>}
   {loading&&!model&&!live?<Spin/>:<FineOntology key={focusSemanticId||role} model={model||{}} liveSnapshot={live} focusSemanticId={focusSemanticId} onOpenRevision={onOpenRevision} onQuery={onQuery} role={role}/>}
  </>:loading&&!model?<Spin/>:<>
   <div className="onto-summary">
    {model&&<><span><b>{model.types.length}</b> 参考对象</span><span><b>{model.types.reduce((n:number,t:Json)=>n+t.properties.length,0)}</b> 参考属性</span><span><b>{model.relations.length}</b> 参考关系</span><span><b>{model.actions.length}</b> 参考动作</span></>}
   </div>
   <div className="onto-types">
    <Input allowClear aria-label="搜索对象类型" placeholder="搜索对象名称或标识" value={search} onChange={e=>{setSearch(e.target.value);setSelection(null);setPropertyPage(1)}}/>
    <div>
     {referenceMatches.map(t=><button key={t.id} aria-label={'本体对象：'+t.label} aria-pressed={typeId===t.id} className={typeId===t.id?'selected':''} onClick={()=>chooseType(t.id)}><b>{t.label}</b><small>参考模型 · {t.kind}</small></button>)}
    </div>
   </div>
   {model&&selected?<>
   <Card className="onto-model" title={layer==='relations'?'业务对象关系':name(typeId)+(layer==='properties'?' · 属性展开':' · 动作关系')} extra={<Tag color="gold">参考模型 · 待逐项确认</Tag>}>
    <Segmented block aria-label="图谱展示层" value={layer} onChange={v=>{setLayer(String(v));setSelection(null)}} options={[{label:'对象关系',value:'relations'},{label:'所选对象属性',value:'properties'},{label:'所选对象动作',value:'actions'}]}/>
    {layer==='properties'&&<Pagination size="small" className="onto-property-pages" current={propertyPage} pageSize={6} total={selected.properties.length} showSizeChanger={false} onChange={setPropertyPage} showTotal={n=>`共 ${n} 项属性，每页展示 6 项`}/>}
    <ModelCanvas nodes={graph.nodes} edges={graph.edges} onSelect={choose} fixed={layer==='relations'}/>
   </Card>
   <Card className="onto-inspector" title={<Space><strong>{selected.label}</strong><Tag>{selected.kind}</Tag><Tag color="gold">待逐项确认</Tag></Space>}>
    <p className="onto-definition">{selected.definition}</p>
    <Descriptions size="small" column={1} items={[{key:'identity',label:'业务身份',children:selected.identity},{key:'mapping',label:'映射边界',children:selected.mapping_note}]}/>
    {selection&&<Alert className="onto-selection" type="info" title={'已选择：'+selection.label} description={selection.constraint||selection.detail?.note||selection.detail?.precondition||'详细定义见下方列表。'}/>}
    <Tabs activeKey={tab} onChange={setTab} items={[
     {key:'properties',label:'属性',children:<Table<Json> size="small" rowKey="id" pagination={false} scroll={{x:680}} dataSource={selected.properties} rowClassName={r=>selection?.detail?.id===r.id?'onto-selected-row':''} columns={[{title:'业务属性',dataIndex:'label'},{title:'字段 / 契约字段',dataIndex:'field',render:v=>v?<code>{v}</code>:'未映射'},{title:'来源层次',dataIndex:'kind'},{title:'状态',dataIndex:'mapping_status',render:v=><Tag color={v==='unmapped'?'gold':'default'}>{mapping[v]||v}</Tag>},{title:'说明',dataIndex:'note',render:v=>v||'按来源定义展示，未据此批准生产使用'}]}/>},
     {key:'relations',label:'关系与约束',children:<Table<Json> size="small" rowKey="id" pagination={false} scroll={{x:780}} dataSource={relations} columns={[{title:'关系',render:(_,r)=><Button type="link" onClick={()=>setSelection({...r,kind:'relation'})}>{name(r.source)} → {r.label} → {name(r.target)}</Button>},{title:'基数',dataIndex:'cardinality'},{title:'范围与约束',render:(_,r)=><>{r.scope}<p>{r.constraint}</p>{r.physical_relation&&<code>物理声明：{r.physical_relation.type}；{r.physical_relation.join.left} → {r.physical_relation.join.right}</code>}</>},{title:'证据',render:(_,r)=><Evidence items={r.evidence}/>} ]}/>},
     {key:'actions',label:'动作',children:<div className="onto-actions">{actions.map((a:Json)=><Card key={a.id} size="small" title={a.label} extra={<Tag color={a.availability==='available'?'green':'gold'}>{a.availability==='available'?'可打开':'尚未接入'}</Tag>}><Descriptions size="small" column={1} items={[{key:'input',label:'输入',children:a.input},{key:'output',label:'输出',children:a.output},{key:'precondition',label:'前置条件',children:a.precondition},{key:'effect',label:'执行影响',children:a.effect==='navigate_only'?'只打开指标查询页面，不自动执行 SQL':'仅定义，当前没有执行能力'}]}/><Button disabled={a.availability!=='available'} onClick={()=>onQuery(a.target_metric)}>{a.availability==='available'?'打开指标预览':'等待接入'}</Button><details className="onto-action-evidence"><summary>动作依据</summary><Evidence items={a.evidence}/></details></Card>)}</div>},
     {key:'mapping',label:'数据映射',children:selected.physical?<Descriptions bordered size="small" column={1} items={[{key:'table',label:'数据表',children:<code>{selected.physical.table}</code>},{key:'key',label:'物理主键',children:selected.physical.primary_key},{key:'grain',label:'来源粒度',children:selected.physical.grain},{key:'partition',label:'分区',children:selected.physical.partition_col}]}/>:<Empty description="尚未绑定独立物理表；接口属性不代表已完成数仓映射。"/>},
     {key:'evidence',label:'来源证据',children:<Evidence items={selected.evidence}/>},
     {key:'instances',label:'业务实例',children:<Empty description="当前未接入业务实例。这里不会把类型节点、历史汇总行或示例订单冒充真实订单与资金流水。"/>},
    ]}/>
   </Card>
   <p className="onto-muted">本地参考模型 · 版本 {model.content_hash.slice(0,16)}</p>
   </>:<Empty description="没有匹配的对象"/>}
  </>}
 </div>;
}
export function BusinessGraph({role,onQuery,initialTab,candidateBatch}:{
 role:string; onQuery:(id:string)=>void; initialTab?:string; candidateBatch?:string;
}){
 const [activeTab,setActiveTab]=useState(initialTab==='governance'||initialTab==='candidates'?initialTab:'ontology');
 const [reviewPage,setReviewPage]=useState('revisions');
 const [openGovernanceForm,setOpenGovernanceForm]=useState(false);
 const [focusRevision,setFocusRevision]=useState<{id:string;seq:number}>();
 const [releaseEpoch,setReleaseEpoch]=useState(0);
 const [focusSemanticId,setFocusSemanticId]=useState<string>();
 const refreshLive=()=>setReleaseEpoch(epoch=>epoch+1);
 function openRevision(id:string){
  setOpenGovernanceForm(false);
  setFocusRevision(previous=>({id,seq:(previous?.seq??0)+1}));
  setReviewPage('revisions');
  setActiveTab('governance');
 }
 function changeSection(key:string){
  setFocusSemanticId(undefined);
  setFocusRevision(undefined);
  setOpenGovernanceForm(false);
  setActiveTab(key);
 }
 return <Tabs className="onto-root-tabs" activeKey={activeTab} onChange={changeSection} destroyOnHidden items={[
  {key:'ontology',label:'对象与建模',children:<OntologyModel role={role} onQuery={onQuery}
    releaseEpoch={releaseEpoch} focusSemanticId={focusSemanticId} onOpenRevision={openRevision}
    onOpenGovernance={()=>{setFocusRevision(undefined);setOpenGovernanceForm(true);setReviewPage('revisions');setActiveTab('governance')}}/>},
  {key:'governance',label:'修订与审核',children:<>
   <Segmented aria-label="修订与审核视图" value={reviewPage} onChange={value=>{setFocusRevision(undefined);setReviewPage(String(value))}}
    options={[{value:'revisions',label:'治理修订'},{value:'history',label:'发布记录与版本'}]} style={{marginBottom:16}}/>
   {reviewPage==='history'?<ReleaseHistory refreshKey={releaseEpoch} showSnapshots={role==='admin'} onOpenRevision={openRevision}/>:
    <GovernedModelsPanel role={role} focusRevision={focusRevision} onActivated={refreshLive}
     onOpenCatalog={id=>{refreshLive();changeSection('ontology');setFocusSemanticId(id)}} autoOpen={openGovernanceForm}
     onAutoOpen={()=>setOpenGovernanceForm(false)} onOpenCandidates={()=>changeSection('candidates')} showFlow/>}
  </>},
  {key:'candidates',label:'候选与审核',children:<Candidates role={role} initialBatch={candidateBatch}/>},
 ]}/>;
}
