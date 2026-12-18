import React, {useEffect, useMemo, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Input, Pagination, Select, Segmented, Space, Spin, Table, Tabs, Tag} from 'antd';
import {ModelCanvas} from './Ontology';
type Json=Record<string,any>;
async function read(path:string,signal:AbortSignal){
 const response=await fetch('/api/graph/'+path,{signal,credentials:'same-origin'});const data=await response.json();
 if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'图谱读取失败');return data;
}
const graphKinds:Record<string,string>={Entity:'entity',Metric:'metric',Concept:'concept',Dimension:'dimension',Column:'property',Table:'table',SourceDocument:'source',ReviewItem:'review',JoinRule:'join'};
const navigation=[{id:'objects',label:'业务对象',kinds:['Entity']},{id:'rules',label:'业务规则',kinds:['Concept','JoinRule']},{id:'metrics',label:'指标',kinds:['Metric']},{id:'dimensions',label:'分析维度',kinds:['Dimension']},{id:'data',label:'数据资产',kinds:['Table','Column']},{id:'governance',label:'证据与治理',kinds:['SourceDocument','ReviewItem']}];
const relationScopes=[{id:'business',label:'业务关系'},{id:'mapping',label:'数据映射'},{id:'evidence',label:'来源证据'},{id:'governance',label:'审核治理'}];
const topics:Record<string,string>={all:'全部业务主题',trade:'交易与资金',user:'用户',sku:'商品',as:'售后',bhv:'用户行为',ad:'广告',ops:'运营',logi:'物流',cus:'客服',unclassified:'未分类'};
const propertyLabels:Record<string,string>={name:'名称',description:'说明',grain:'数据粒度',primaryKey:'身份主键',warehouse:'所属数仓',aggregation:'聚合方式',measure:'度量字段',definitionReview:'原口径审核状态',reviewLevel:'审核层级',mappingStatus:'映射状态',dataType:'字段类型',columnComment:'字段说明',tableName:'数据表',fieldName:'字段名称',database:'数据库',layer:'数仓分层',partition:'分区字段',definitionStatus:'字段定义状态',sourcePath:'来源文件',sourceLocator:'原文位置',sourceHash:'来源摘要',sourceVersion:'来源版本',importStatus:'导入状态',sha256:'文档摘要',fileKind:'文档类型',state:'原确认状态',confirmationItem:'确认事项',cardinality:'关系基数',ddlStatus:'DDL 状态',onlineStatus:'线上核验状态'};
function parsed(value:any){try{const result=JSON.parse(value);return result&&typeof result==='object'&&!Array.isArray(result)?result:{}}catch{return {}}}
function ObjectFields({definition}:{definition:Json}){
 const keys=Object.entries(definition.keys||{});
 const attributes=Array.isArray(definition.attributes)?definition.attributes:[];
 return <>
   {keys.length>0&&<Descriptions size="small" title="键字段映射" column={2} items={keys.map(([name,field])=>({key:name,label:name,children:String(field)}))}/>}
   {attributes.length>0&&<Table<Json> size="small" rowKey={(_,index)=>String(index)} dataSource={attributes} pagination={false} columns={[
     {title:'业务属性',render:(_,row)=>row.label||row.name||'待命名'},
     {title:'来源字段',render:(_,row)=><code>{row.field||row.name||'待映射'}</code>},
     {title:'来源说明',render:(_,row)=>row.description||row.comment||'待补说明'},
   ]}/>}
 </>;
}
function KnowledgeDetails({detail,kindLabel}:{detail:Json,kindLabel:(kind:string)=>string}){
 const p=detail.node.properties,definition=parsed(p.definitionJson);
 const excludedSource=JSON.stringify(p).includes('dwd_ec.dwd_trade_df_order_detail');
 const rows=(keys:string[])=>keys.filter(k=>p[k]!==undefined&&p[k]!=='').map(k=>({key:k,label:propertyLabels[k]||k,children:<Value value={p[k]}/> }));
 const overview=rows(['description','grain','primaryKey','aggregation','measure','definitionReview']);
 if(definition.condition)overview.push({key:'condition',label:'适用条件',children:<Value value={definition.condition}/>});
 if(definition.filters)overview.push({key:'filters',label:'过滤规则',children:<Value value={JSON.stringify(definition.filters)}/>});
 if(definition.time_semantics)overview.push({key:'time',label:'时间口径',children:<Value value={JSON.stringify(definition.time_semantics)}/>});
 if(definition.physical_preferred)overview.push({key:'physical',label:'来源映射',children:<span>{typeof definition.physical_preferred==='string'?definition.physical_preferred:[definition.physical_preferred.table,definition.physical_preferred.layer,definition.physical_preferred.partition_col&&('分区 '+definition.physical_preferred.partition_col)].filter(Boolean).join(' · ')}</span>});
 const evidence=rows(['sourcePath','sourceLocator','sourceVersion','sourceHash','sha256','fileKind']);
 return <Card className="openspg-detail" title={detail.node.label+' · 知识说明'} extra={<Tag>{kindLabel(detail.node.kind)}</Tag>}>
  <p className="onto-muted">当前为来源登记的语义快照；口径确认、候选审核与正式发布分别管理。</p>
  {excludedSource&&<Alert type="warning" showIcon title="该来源已排除" description="当前节点仍保留历史映射证据，不能作为新需求的开发来源。请改用已登记的 DWD/DWS 替代表，并重新核对粒度和关联键。"/>}
  <Tabs key={detail.node.key} defaultActiveKey="definition" items={[
   {key:'definition',label:'业务定义',children:overview.length?<Descriptions column={1} items={overview}/>:<Empty description="来源尚未登记业务说明，可查看属性或关联知识。"/>},
   {key:'properties',label:'属性与数据',children:<><Descriptions column={1} items={rows(['warehouse','tableName','fieldName','dataType','columnComment','database','layer','partition','mappingStatus','definitionStatus','ddlStatus','onlineStatus','cardinality'])}/>{(definition.attributes||definition.keys)&&<ObjectFields definition={definition}/>}</>},
   {key:'evidence',label:'原文与审核依据',children:<><Descriptions column={1} items={evidence}/>{p.recordJson&&<Value value={p.recordJson}/>}<p>从上方“来源证据”或“审核治理”可以进入关联的文档与确认记录。文档中的确认记录不代表整体已发布。</p></>},
   {key:'technical',label:'技术原文与版本',children:<><Descriptions column={1} size="small" items={[{key:'id',label:'节点标识',children:detail.node.id},{key:'read',label:'本次读取',children:new Date(detail.read_at).toLocaleString()},{key:'verified',label:'上次全量验收',children:detail.verified_at},{key:'version',label:'基线版本',children:detail.content_hash}]}/><Table size="small" rowKey="field" pagination={{pageSize:10,showSizeChanger:false}} scroll={{x:650}} dataSource={Object.entries(p).map(([field,value])=>({field,value}))} columns={[{title:'属性',dataIndex:'field',width:180},{title:'来源原值',dataIndex:'value',render:value=><Value value={value}/>}]}/></>}
  ]}/>
 </Card>
}
function Value({value}:{value:any}){
 let text=String(value);try{text=JSON.stringify(JSON.parse(text),null,2)}catch{}
 return <pre className="fine-definition">{text}</pre>;
}
export function OpenSPG(){
 const [status,setStatus]=useState<Json|null>(null),[catalog,setCatalog]=useState<Json|null>(null),[detail,setDetail]=useState<Json|null>(null);
 const [error,setError]=useState(''),[statusError,setStatusError]=useState(''),[nodeError,setNodeError]=useState('');
 const [section,setSection]=useState('objects'),[kind,setKind]=useState('Entity'),[search,setSearch]=useState(''),[page,setPage]=useState(1),[linkPage,setLinkPage]=useState(1),[nonce,setNonce]=useState(0),[relationScope,setRelationScope]=useState('business'),[topic,setTopic]=useState('all');
 const [selected,setSelected]=useState({kind:'Entity',id:'ec_order'}),[history,setHistory]=useState<{kind:string,id:string}[]>([]);
 const [inspect,setInspect]=useState<Json|null>(null);
 useEffect(()=>{const controller=new AbortController();setStatus(null);setStatusError('');
  read('status',controller.signal).then(setStatus).catch(e=>{if(e.name!=='AbortError')setStatusError(e.message)});return()=>controller.abort();},[nonce]);
 useEffect(()=>{const controller=new AbortController();setCatalog(null);setError('');
  read('nodes?'+new URLSearchParams({kind,search,topic,page:String(page),page_size:'8'}),controller.signal).then(setCatalog).catch(e=>{if(e.name!=='AbortError')setError(e.message)});return()=>controller.abort();},[kind,search,topic,page,nonce]);
 useEffect(()=>{const controller=new AbortController();setDetail(null);setInspect(null);setNodeError('');
  read('neighborhood?'+new URLSearchParams({kind:selected.kind,node_id:selected.id,scope:relationScope,page:String(linkPage),page_size:'6'}),controller.signal).then(setDetail).catch(e=>{if(e.name!=='AbortError')setNodeError(e.message)});return()=>controller.abort();},[selected,relationScope,linkPage,nonce]);
 const graph=useMemo(()=>({nodes:(detail?.nodes||[]).map((n:Json)=>({...n,id:n.key,kind:graphKinds[n.kind]||n.kind,remote_kind:n.kind,remote_id:n.id})),edges:(detail?.items||[]).map((e:Json)=>({...e,label:e.display_label,kind:'relation'}))}),[detail]);
 const name=(key:string)=>detail?.nodes.find((n:Json)=>n.key===key)?.label||key;
 const kindLabel=(k:string)=>status?.types.find((t:Json)=>t.kind===k)?.label||k;
 function choose(k:string,id:string,back=false){if(!back)setHistory(h=>[...h.slice(-19),selected]);setSelected({kind:k,id});setLinkPage(1);setRelationScope(['Table','Column','Warehouse'].includes(k)?'mapping':['SourceDocument'].includes(k)?'evidence':'business');setInspect(null)}
 function chooseSection(id:string){const nav=navigation.find(x=>x.id===id)||navigation[0];setSection(id);setKind(nav.kinds[0]);setSearch('');setPage(1);setTopic('all');setLinkPage(1)}
 const currentNav=navigation.find(x=>x.id===section)||navigation[0];
 const scopeEdges=detail?.items||[];
 return <div className="onto-workspace openspg-workspace">
  <div className="page-heading"><div><div className="eyebrow">BUSINESS KNOWLEDGE</div><h1>本体知识图谱</h1><p>先理解业务对象与规则，再查看指标、数据映射和来源依据。</p></div><Button onClick={()=>setNonce(n=>n+1)}>重新读取图谱</Button></div>
  {statusError?<Alert type="error" showIcon title={statusError}/>:status?<>
   <details className="knowledge-connection"><summary><Tag color="green">SPG 实时读取</Tag>连接、快照与能力范围</summary><p>SPG 已连接 · 项目 {status.project_id}。当前读取数仓语义快照，不包含真实订单记录；自动生成仍待配置。</p><p>基线 {Object.values(status.expected_counts).reduce((n:any,v:any)=>n+v,0) as number} 节点 / {status.expected_edges} 关系 · {status.content_hash.slice(0,16)}</p></details>
   {status.sources_changed.length>0&&<Alert type="warning" title={'本地来源有 '+status.sources_changed.length+' 项变化，当前显示上次已验收快照'} description="来源变化需经过差异检查和同步；刷新本页不会自动发布新版本。"/>}
  </>:<Spin/>}
  {(catalog?.drift||detail?.drift)&&<Alert type="warning" showIcon title="检测到 SPG 内容与已验收基线不同" description="显示服务端实际内容；本次检查覆盖所选类型和邻域，不会覆盖手工修改或推进已验收版本。"/>}
  <div className="fine-explorer">
   <Card className="fine-browser" size="small" title="业务知识导航">
    <div className="knowledge-sections">{navigation.map(item=><button key={item.id} className={section===item.id?'selected':''} onClick={()=>chooseSection(item.id)}><b>{item.label}</b><small>{item.kinds.map(k=>kindLabel(k)).join(' / ')}</small></button>)}</div>
    <Input.Search key={section} allowClear aria-label="搜索业务知识" placeholder="输入名称或 ID，回车搜索" onSearch={value=>{setSearch(value);setPage(1)}}/>
    <p className="knowledge-section-caption">{currentNav.label} · 先按业务用途定位，再查看技术类型</p><Select aria-label="SPG 资产类别" style={{width:'100%',margin:'12px 0'}} value={kind} onChange={value=>{setKind(value);setPage(1)}} options={currentNav.kinds.map(k=>({value:k,label:kindLabel(k)}))}/>
    {['Entity','Metric','Concept','Dimension'].includes(kind)&&<Select aria-label="业务主题" style={{width:'100%'}} value={topic} onChange={value=>{setTopic(value);setPage(1)}} options={Object.entries(topics).map(([value,label])=>({value,label}))}/>}
    {error?<Alert type="error" title={error}/>:!catalog?<Spin/>:<><div className="fine-asset-list">{catalog.items.map((n:Json)=><button key={n.key} aria-label={'SPG 资产：'+n.label} aria-pressed={selected.kind===n.kind&&selected.id===n.id} className={selected.kind===n.kind&&selected.id===n.id?'selected':''} onClick={()=>choose(n.kind,n.id)}><b>{n.label}</b><small>{n.id}</small><span>{kindLabel(n.kind)} · {topics[n.topic]||n.topic}</span></button>)}{!catalog.total&&<Empty description="没有匹配的节点"/>}</div><Pagination simple size="small" current={page} pageSize={8} total={catalog.total} onChange={setPage}/><p>匹配 {catalog.total} 项</p></>}
   </Card>
   <Card className="openspg-neighborhood fine-local-graph" size="small" title={detail?.node.label||'节点邻域'} extra={<Button disabled={!history.length} onClick={()=>{const previous=history[history.length-1];choose(previous.kind,previous.id,true);setHistory(h=>h.slice(0,-1))}}>返回上一节点</Button>}>
    {nodeError?<Alert type="error" title={nodeError}/>:!detail?<Spin/>:<>
     <Segmented className="relation-scope" size="small" value={relationScope} onChange={value=>{setRelationScope(String(value));setLinkPage(1)}} options={relationScopes.map(x=>({value:x.id,label:x.label+' ('+(detail.scope_counts?.[x.id]||0)+')'}))}/>
     <ModelCanvas nodes={graph.nodes} edges={graph.edges} fixed={false} onSelect={n=>n.kind==='relation'?setInspect(n):choose(n.remote_kind,n.remote_id)} caption="节点和关系来自 SPG 当前快照；映射声明不等同于完整 SQL 血缘或生产批准。"/>
<Pagination size="small" current={linkPage} pageSize={6} total={detail.total} showSizeChanger={false} onChange={setLinkPage} showTotal={n=>'当前范围共 '+n+' 条关系'}/>
     {!detail.total&&<Empty description="此类关系尚未登记；可切换数据映射、来源证据或审核治理，不代表业务上不存在关系。"/>}
     <div className="fine-neighbors">{scopeEdges.map((e:Json)=>{const target=e.source===detail.node.key?{kind:e.target_type,id:e.target_id,key:e.target}:{kind:e.source_type,id:e.source_id,key:e.source};return <Button size="small" key={e.id} onClick={()=>choose(target.kind,target.id)}>{e.display_label} · {name(target.key)}</Button>})}</div>
     {inspect&&<Alert type="info" title={inspect.display_label} description={name(inspect.source)+' → '+name(inspect.target)}/>}
    </>}
   </Card>
  </div>
  {detail&&<KnowledgeDetails detail={detail} kindLabel={kindLabel}/>}
 </div>;
}
