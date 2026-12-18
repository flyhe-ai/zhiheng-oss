import React, {useMemo, useRef, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Input, Pagination, Select, Space, Table, Tag} from 'antd';
import {Evidence, ModelCanvas} from './Ontology';
import {GovernedModelsPanel} from './GovernedModelsPanel';
import {ReferenceEntityDraftButton} from './ReferenceEntityDraftButton';
import {referenceSeed} from './ontologyStudio';
import {catalogCardMatches,unifiedOntologyCatalog} from './ontologyCatalogView.mjs';
import {PublishedDefinition} from './PublishedDefinition';
import {ObjectDetailTabs,type DetailTab} from './ObjectDetailTabs';
import type {LiveSnapshot} from './liveRevisionState';
type Json=Record<string,any>;
const kinds:Record<string,string>={entity:'语义实体',business:'跨系统业务身份',concept:'业务规则',identity:'业务身份',property:'属性',relation:'关系',action:'动作',lifecycle:'生命周期',metric:'指标',dimension:'维度'};
const actionStatus=(action:Json)=>action.availability==='available'?{label:'可打开预览',color:'green'}:{label:'待接入',color:'gold'};
const domains:Record<string,string>={trade:'交易与资金',user:'用户',sku:'商品',as:'售后',bhv:'行为',ad:'广告',ops:'运营',logi:'物流',cus:'客服',unspecified:'未登记'};
function Definition({value}:{value:any}){return <pre className="fine-definition">{typeof value==='string'?value:JSON.stringify(value,null,2)}</pre>}
function PropertyDetails({property}:{property:Json}){
 return <div><p>表：<code>{property.table}</code>。类型、可空性、单位未登记时保持未知。</p>
  {property.enum_values&&<><Tag color="gold">{property.enum_status}</Tag><Table rowKey="value" size="small" pagination={false} dataSource={property.enum_values} columns={[{title:'编码',dataIndex:'value'},{title:'业务含义',dataIndex:'label'}]}/></>}
  <Evidence items={property.evidence||[]}/>
 </div>;
}
export function FineOntology({model,onQuery,role,liveSnapshot,focusSemanticId,onOpenRevision}:{
 model:Json;onQuery:(id:string)=>void;role:string;liveSnapshot?:LiveSnapshot|null;
 focusSemanticId?:string;onOpenRevision?:(id:string)=>void;
}){
 const [governanceSeed,setGovernanceSeed]=useState<Json|null>(null),[showGraph,setShowGraph]=useState(false);
 const graphDetails=useRef<HTMLDetailsElement>(null);
 const canEdit=['admin','reviewer'].includes(role);
 const all=useMemo(()=>unifiedOntologyCatalog(model.fine_catalog,liveSnapshot?.items,model.content_hash),[model.fine_catalog,model.content_hash,liveSnapshot]);
 const byId=useMemo(()=>Object.fromEntries(all.flatMap(card=>[
  ...(card.reference?[[card.reference.id,card]]:[]),[card.id,card]
 ])),[all]);
 const [chosenId,setSelectedId]=useState<string|null>(null),[assetType,setAssetType]=useState(focusSemanticId?'all':'entity'),[domain,setDomain]=useState('all');
 const [exactFocus,setExactFocus]=useState(!!focusSemanticId);
 const [search,setSearch]=useState(focusSemanticId||''),[page,setPage]=useState(1),[linkPage,setLinkPage]=useState(1),[graphScope,setGraphScope]=useState('auto');
 const [history,setHistory]=useState<string[]>([]),[selectedLink,setSelectedLink]=useState<Json|null>(null),[tab,setTab]=useState('definition'),[fieldSearch,setFieldSearch]=useState('');
 const items=all.filter(card=>catalogCardMatches(card,search,assetType,domain)&&(!exactFocus||card.live?.semantic_id===focusSemanticId));
 const selectedId=chosenId??(exactFocus?focusSemanticId:items[0]?.id)??'';
 const selectedCard=byId[selectedId];
 const selected=selectedCard?.reference;
 const live=selectedCard?.live;
 const sourceId=selected?.id||selectedId;
 const links=(model.fine_relations||[]).filter((r:Json)=>r.source===sourceId||r.target===sourceId);
 const referenceById=useMemo(()=>new Map<string,Json>((model.fine_catalog||[]).map((row:Json)=>[row.id,row])),[model.fine_catalog]);
 const peer=(id:string)=>byId[id]||referenceById.get(id);
 const neighbor=(r:Json)=>peer(r.source===sourceId?r.target:r.source);
 const objectKinds=['entity','business'];
 const scope=graphScope==='auto'?(links.some((r:Json)=>objectKinds.includes(neighbor(r)?.asset_type))?'objects':'all'):graphScope;
 const visibleLinks=links.filter((r:Json)=>neighbor(r)).filter((r:Json)=>scope==='all'||(scope==='objects')===objectKinds.includes(neighbor(r)?.asset_type));
 const currentLinkPage=Math.min(linkPage,Math.max(1,Math.ceil(visibleLinks.length/6)));
 const pageLinks=visibleLinks.slice((currentLinkPage-1)*6,currentLinkPage*6);
 const graph=useMemo(()=>{
  const localLinks=visibleLinks.slice((currentLinkPage-1)*6,currentLinkPage*6);
  const ids=new Set<string>([sourceId,...localLinks.flatMap((r:Json)=>[r.source,r.target])]);
  return {nodes:[...ids].map(id=>({id,label:peer(id)?.label||id,kind:peer(id)?.asset_type||'business'})),edges:localLinks.map((r:Json)=>({...r,kind:'relation'}))};
 },[byId,model,sourceId,scope,currentLinkPage]);
 function openReferenceGraph(){
  const panel=graphDetails.current;
  if(panel){panel.open=true;panel.scrollIntoView({block:'start'});panel.querySelector('summary')?.focus({preventScroll:true})}
 }
 function resetFilters(){
  setExactFocus(false);setSelectedId(null);setSelectedLink(null);setLinkPage(1);setGraphScope('auto');
  setHistory([]);setFieldSearch('');setTab('definition');setPage(1);
 }
 function choose(id:string,record=true){
  const next=byId[id];
  if(!next)return;
  if(record&&selectedId!==next.id)setHistory(h=>[...h.slice(-19),selectedId]);
  let index=items.findIndex(card=>card.id===next.id);
  if(index<0){
   setExactFocus(false);setDomain('all');setAssetType('all');setSearch('');
   index=all.findIndex(card=>card.id===next.id);
  }
  setPage(Math.floor(index/8)+1);
  setSelectedId(next.id);setSelectedLink(null);setLinkPage(1);setGraphScope('auto');setFieldSearch('');
  setTab('definition');
 }
 const name=(id:string)=>peer(id)?.label||id;
 const objectLink=(id:string)=>byId[id]?<Button type="link" onClick={()=>choose(id)}>{name(id)}</Button>:<span>{name(id)}</span>;
 const record=selected?.definition||{};
 const actions=(model.actions||[]).filter((a:Json)=>(selected?.action_ids||[]).includes(a.id));
 const props=(selected?.properties||[]).filter((p:Json)=>(p.label+' '+p.field).toLowerCase().includes(fieldSearch.toLowerCase()));
 function prepareAction(action:Json){
  const stableId=String(action.id||action.label||'action').toLowerCase().replace(/[^a-z0-9_.-]+/g,'_').replace(/^[^a-z]+/,'action_').slice(0,80);
  setGovernanceSeed({values:{kind:'action',semantic_id:'biz:action.'+stableId,name:action.label,description:action.output||action.label,preconditions:[],inputs:[],outputs:[],execution_level:action.availability==='available'?'read_only':'plan_only'},blocks:[],search:action.label,note:'这是“'+action.label+'”的待完善动作修订。原配置覆盖：'+(action.subjects||[]).map(name).join('、')+'。请选择一个主要对象，并补齐结构化输入、输出和可核验证据；保存后仍是待审修订，不会自动执行。'});
 }
 const relationTable=(rows:Json[]) => <Table<Json> size="small" rowKey="id" pagination={rows.length>10?{pageSize:10,showSizeChanger:false}:false} scroll={{x:750}} dataSource={rows} columns={[
  {title:'对象关系',render:(_,r)=><>{objectLink(r.source)}<span> → {r.label} → </span>{objectLink(r.target)}</>},
  {title:'关联键 / 基数声明',render:(_,r)=><>{r.join?<code>{r.join.left} → {r.join.right}</code>:<span>物理键未登记</span>}<p>{r.cardinality||'语义定义归属'}</p></>},
  {title:'约束与证据',render:(_,r)=><><p>{r.constraint||r.scope||'仅表示来源定义中的引用，不是可直接执行的数仓关联。'}</p><details><summary>查看该关系原文</summary><Evidence items={r.evidence||[]}/></details></>}
 ]}/>;
 const referenceTabs:DetailTab[]=selected?[
    {key:'definition',label:'业务定义',children:<><Descriptions column={1} size="small" bordered items={[{key:'id',label:'语义标识',children:<code>{selected.id}</code>},{key:'kind',label:'资产类别 / 业务域',children:(kinds[selected.asset_type]||selected.asset_type)+' / '+(domains[selected.domain]||selected.domain)},{key:'identity',label:'身份 / 主键声明',children:selected.identity||record.identity||record.primary_key||'来源未登记'},{key:'grain',label:'数据粒度',children:record.grain||'来源未登记'},{key:'condition',label:'业务条件',children:record.condition?<Definition value={record.condition}/>: '无直接条件；可查看关联规则'},{key:'measure',label:'度量与时间',children:record.measure?<Definition value={{aggregation:record.aggregation,measure:record.measure,time:record.time_semantics}}/>:'不适用'},{key:'mapping',label:'物理映射',children:selected.physical?<Definition value={selected.physical}/>: '未映射物理表'}]}/>{record.filters&&<><h3>过滤条件</h3>{record.filters.map((f:Json,i:number)=><div key={i} className="fine-filter-rule">{f.concept?<><Button type="link" onClick={()=>choose(f.concept)}>{name(f.concept)}</Button><Definition value={byId[f.concept]?.reference?.definition?.condition}/></>:<Definition value={f.condition}/>}</div>)}</>}{selected.contract_properties&&<><h3>参考契约属性</h3><Definition value={selected.contract_properties}/></>}{record.enum_source&&<><h3>枚举字典来源</h3><Definition value={record.enum_source}/></>}{record.lineage_sources&&<><h3>来源声明</h3><Definition value={record.lineage_sources}/></>}{selected.query_metric&&<Button onClick={()=>onQuery(selected.query_metric)}>打开已接入的指标预览</Button>}</>},
    {key:'properties',label:'属性 '+selected.properties.length,children:<>{canEdit&&<Button style={{marginBottom:12}} onClick={()=>setGovernanceSeed(referenceSeed(selected,'property'))}>添加属性</Button>}{selected.properties.length?<><Input allowClear aria-label="筛选对象属性" placeholder="筛选字段或业务属性" value={fieldSearch} onChange={e=>setFieldSearch(e.target.value)}/><Table<Json> size="small" rowKey="id" pagination={{pageSize:10,showSizeChanger:false}} scroll={{x:620}} dataSource={props} expandable={{expandedRowRender:p=><PropertyDetails property={p}/>}} columns={[{title:'属性',dataIndex:'label'},{title:'物理字段',dataIndex:'field',render:v=><code>{v}</code>},{title:'维护',render:(_,p)=>canEdit?<Button type="link" onClick={()=>setGovernanceSeed(referenceSeed(selected,'property',p))}>整理属性</Button>:'只读'},{title:'枚举',render:(_,p)=>p.enum_values?p.enum_values.length+' 项枚举':'—'}]}/></>:<Empty description="此资产未登记实体物理属性。概念条件、维度字段和契约属性在“业务定义”中查看。"/>}</>},
    {key:'relations',label:'关系 '+links.length,children:<><Button onClick={openReferenceGraph}>查看来源关系图</Button>{canEdit&&<Button style={{marginBottom:12}} onClick={()=>setGovernanceSeed(referenceSeed(selected,'relation'))}>添加关系</Button>}{relationTable(links)}</>},
    {key:'constraints',label:'约束',children:<>{canEdit&&<Button style={{marginBottom:12}} onClick={()=>setGovernanceSeed(referenceSeed(selected,'rule'))}>添加业务约束</Button>}<Descriptions bordered column={1} items={[{key:'identity',label:'身份声明',children:selected.identity||record.identity||record.primary_key||'未登记，需核实唯一范围'},{key:'grain',label:'数据粒度',children:record.grain||'未登记'},{key:'condition',label:'过滤条件',children:record.condition?<Definition value={record.condition}/>:'未登记直接条件'}]}/>{record.filters&&<Definition value={record.filters}/>}<h4>关系基数、时间与范围</h4>{relationTable(links)}<p className="onto-muted">这里展示来源声明；文字约束不等于已执行数据校验或形式化推理。</p></>},
    {key:'mapping',label:'数据绑定',children:<>{selected.physical?<Descriptions bordered column={1} items={Object.entries(selected.physical).map(([key,value])=>({key,label:({table:'来源表',primary_key:'主键声明',grain:'来源粒度',partition_col:'快照分区',layer:'数仓层次'} as Json)[key]||key,children:<Definition value={value}/>}))}/>:<Empty description="此对象未登记独立物理表映射"/>}<h4>属性字段绑定</h4><Table<Json> size="small" rowKey="id" dataSource={selected.properties||[]} pagination={{pageSize:8,showSizeChanger:false}} columns={[{title:'业务属性',dataIndex:'label'},{title:'数据表',dataIndex:'table',render:v=>v||'未登记'},{title:'来源字段',dataIndex:'field',render:v=>v||'未登记'}]} scroll={{x:550}}/>{canEdit&&<Button onClick={()=>setGovernanceSeed(referenceSeed(selected,'property'))}>维护字段绑定</Button>}<p className="onto-muted">映射不是可执行查询授权。属性绑定使用已审核对象与原文证据，查询和实例执行仍需独立的受审契约。</p></>},
    {key:'evidence',label:'原文证据',children:<Evidence items={selected.evidence||[]}/>},
    {key:'actions',label:'动作',children:actions.length?<div className="fine-action-list">{actions.map((a:Json)=>{const status=actionStatus(a);return <Card key={a.id} size="small" className="fine-action-card" title={<Space wrap><strong>{a.label}</strong><Tag color={status.color}>{status.label}</Tag></Space>}><div className="fine-action-grid"><div><small>需要提供</small><p>{a.input||'尚未定义'}</p></div><div><small>将得到</small><p>{a.output||'尚未定义'}</p></div><div className="fine-action-prerequisite"><small>使用条件 / 当前缺口</small><p>{a.precondition||'尚未登记'}</p></div></div><div className="fine-action-footer">{a.availability==='available'?<><span>此动作只会打开查询预览，执行仍按查询页权限和确认流程办理。</span><Button type="primary" onClick={()=>onQuery(a.target_metric)}>打开预览</Button></>:<><span>目前展示的是规划定义，尚不能运行。</span>{canEdit&&<Button onClick={()=>prepareAction(a)}>完善动作定义</Button>}</>}</div><details className="onto-action-evidence"><summary>查看动作依据</summary><Evidence items={a.evidence||[]}/></details></Card>})}</div>:<Empty description="该资产尚未绑定动作定义。"/>}
 ]:[];
 return <div className="fine-workspace">
  <details className="fine-method"><summary>图谱是怎么解析的？查看当前来源与规则</summary><ol>{(model.parsing?.steps||[]).map((s:string)=><li key={s}>{s}</li>)}</ol>{(model.parsing?.limits||[]).map((s:string)=><p key={s}>{s}</p>)}  <div className="fine-counts">{Object.entries(kinds).map(([key,label])=><span key={key}><b>{all.filter(item=>item.asset_type===key).length}</b>{label}</span>)}</div><p>目录同时显示参考模型与当前可见的已上线定义。参考指标和分析维度在「知识与指标」浏览。</p></details>
  <div className="fine-explorer">
   <Card className="fine-browser" size="small" title="语义目录">
    <Input allowClear aria-label="搜索细粒度语义资产" placeholder="名称、ID、别名或表名" value={search} onChange={e=>{resetFilters();setSearch(e.target.value)}}/>
    <div className="fine-filters"><Select aria-label="语义资产类别" value={assetType} onChange={v=>{resetFilters();setAssetType(v)}} options={[{value:'all',label:'全部类别'},...Object.entries(kinds).map(([value,label])=>({value,label}))]}/><Select aria-label="业务领域" value={domain} onChange={v=>{resetFilters();setDomain(v)}} options={[{value:'all',label:'全部业务域'},...Object.entries(domains).map(([value,label])=>({value,label}))]}/></div>
    <div className="fine-asset-list">{items.slice((page-1)*8,page*8).map(x=><button key={x.id} aria-label={'语义资产：'+x.label} data-revision-id={x.live?.revision_id} title={x.live?.content_hash} aria-pressed={selectedId===x.id} className={selectedId===x.id?'selected':''} onClick={()=>choose(x.id)}><b>{x.label}</b><small>{x.id}</small><span>{kinds[x.asset_type]||x.asset_type}{x.domain?' · '+(domains[x.domain]||x.domain):''}</span><Tag color={x.live?'green':undefined}>{x.live?'已上线':'来源参考'}</Tag></button>)}{!items.length&&<Empty description="没有匹配的资产"/>}</div>
    <Pagination simple size="small" current={page} pageSize={8} total={items.length} onChange={setPage}/><p className="onto-muted">匹配 {items.length} 项</p>
   </Card>

  <div className="fine-object-workspace">
  {live&&liveSnapshot?<PublishedDefinition key={live.revision_id+':'+liveSnapshot.generation} catalog={liveSnapshot} item={live} onOpenRevision={onOpenRevision} tab={tab} onTab={setTab} reference={selected} referenceTabs={referenceTabs}/>:
   !selected||exactFocus&&!live?<Empty description={exactFocus?'所选定义未收录于当前可见版本':'请从目录选择对象'}/>:<>
  <Card className="fine-detail" title={selected.label} extra={<Space wrap><Tag color="gold">来源参考 / 待核验</Tag>{canEdit && selected.asset_type==='entity' && selected.id.startsWith('ec_') && onOpenRevision && <ReferenceEntityDraftButton assetId={selected.id} onOpenRevision={onOpenRevision}/>}
   {canEdit&&<Button onClick={()=>setGovernanceSeed(referenceSeed(selected,selected.asset_type==='entity'?'entity':selected.asset_type==='metric'?'metric':selected.asset_type==='dimension'?'dimension':'rule'))}>整理定义</Button>}</Space>}>
   <p>{selected.business_definition||record.description||record.definition||'以下内容按语义来源原样登记，尚未据此完成业务确认。'}</p>
   {selected.mapping_note&&<Alert type="info" title={selected.mapping_note}/>}
   <ObjectDetailTabs selected={tab} onSelect={setTab} items={referenceTabs}/>
  </Card></>}
  {selected&&<details ref={graphDetails} className="object-graph-toggle" onToggle={e=>setShowGraph(e.currentTarget.open)}><summary>查看当前对象的关系图</summary>
   {showGraph&&selected&&<Card className="fine-local-graph" size="small" title={<Space wrap><strong>{selected.label}</strong><Tag>来源参考</Tag></Space>} extra={<Button disabled={!history.length} onClick={()=>{choose(history[history.length-1],false);setHistory(h=>h.slice(0,-1))}}>返回上一个</Button>}>
    <div className="fine-graph-toolbar"><Select aria-label="局部图谱范围" value={scope} onChange={v=>{setGraphScope(v);setSelectedLink(null);setLinkPage(1)}} options={[{value:'objects',label:'业务对象与订单角色'},{value:'semantics',label:'规则、维度与指标'},{value:'all',label:'全部直接关联'}]}/><span>已登记 {links.length} 条直接关联 · 当前范围 {visibleLinks.length} 条</span></div>
    <ModelCanvas nodes={graph.nodes} edges={graph.edges} fixed={false} onSelect={item=>{if(item.kind==='relation'){setSelectedLink(item);setTab('relations')}else if(byId[item.id])choose(item.id);else {const link=pageLinks.find((r:Json)=>r.source===item.id||r.target===item.id);if(link){setSelectedLink(link);setTab('relations')}}}}/>
    {selectedLink&&<Alert className="onto-selection" type="info" title={'已选择：'+selectedLink.label} description={<><p>{name(selectedLink.source)} → {name(selectedLink.target)}</p>{selectedLink.constraint||selectedLink.scope}{selectedLink.evidence?.length>0&&<Evidence items={selectedLink.evidence}/>}</>}/>}
    <Pagination size="small" current={currentLinkPage} pageSize={6} total={visibleLinks.length} showSizeChanger={false} onChange={n=>{setSelectedLink(null);setLinkPage(n)}} showTotal={n=>'共 '+n+' 条，每页最多 6 条关联'}/>
    <div className="fine-neighbors">{pageLinks.map((r:Json)=><Button key={r.id} size="small" onClick={()=>{const target=neighbor(r).id;if(byId[target])choose(target);else {setSelectedLink(r);setTab('relations')}}}>{r.label} · {neighbor(r).label}</Button>)}</div>
    {!visibleLinks.length&&<p className="onto-muted">此范围没有已登记关系，可切换“全部直接关联”或查看下方定义。</p>}
   </Card>}
  </details>}
  </div></div>
  {governanceSeed&&<GovernedModelsPanel key={selectedId+JSON.stringify(governanceSeed.values)} role={role} seed={governanceSeed} autoOpen onDismiss={()=>setGovernanceSeed(null)}/>}
 </div>;
}
