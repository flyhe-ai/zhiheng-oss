import React, {useCallback, useEffect, useRef, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Input, Segmented, Space, Spin, Table, Tabs, Tag} from 'antd';
import './ecommerce.css';
import {catalogFamilyNodes, metricCatalogView, type MetricFamilyNode} from './metricCatalogView';
import {MetricExampleShowcase} from './MetricExampleShowcase';
import {EcommerceTrial} from './EcommerceTrial';
import type {CandidateTrialBinding} from './ecommerceTrialView';
import {ecommerceApi as api, ecommerceDateTime as dateTime} from './ecommerceTrialView';
import {MetricFilterRules} from './MetricFilterRules';
import {gmvTimeViews, type TimeView} from './gmvTimeViews';
import {analysisDimensionRows} from './analysisCatalogView.mjs';
import {CatalogDependencyGraph} from './MetricSnapshotGraph';

export {Trend} from './EcommerceTrial';
type Json = Record<string, any>;
type Mode = 'catalog' | 'graph' | 'query';
const labels:Record<string,string> = {approved:'历史口径已确认',trial_definition:'试算定义',pending:'待业务确认',needs_definition:'定义待明确',pending_time:'成功时间待核实',not_recorded:'未登记确认',conflict:'确认记录冲突'};
const tag=(state:string)=><Tag color={state==='approved'?'green':state==='conflict'?'red':'gold'}>{labels[state]||state||'未登记确认'}</Tag>;
const metricBadge=(item:Json)=>item.directory_only?<Tag color="green">已上架</Tag>:tag(item.business_status);
const captions:Record<string,string>={ec_gmv:'商品成交金额，不含运费',ec_valid_order_cnt:'有效状态，按归一订单号去重',ec_refund_amount:'成功退款流水，时间依据待核实'};
const isSourceReport=(item:Json)=>item.directory_only && item.origin==='metabase_card';

function DirectoryMetricDetails({item}:{item:Json}){
  return <Card title={<Space>{item.label}{metricBadge(item)}</Space>}>
    {item.source_changed&&<Alert type="warning" showIcon title="来源已有变化，当前展示上次上架的版本"/>}
    <p className="ec-definition">{item.definition}</p>
    <Descriptions className="metric-rule-details" bordered size="small" column={1} items={[
      {key:'id',label:'指标编码',children:<code>{item.id}</code>},
      {key:'measure',label:'度量表达式',children:<code>{item.measure}</code>},
      {key:'filters',label:'过滤规则',children:<MetricFilterRules analysis={item.filter_analysis} legacyFilters={item.filters}/>},
      {key:'tables',label:'来源表',children:item.tables.length?item.tables.map((table:string)=><div key={table}><code>{table}</code></div>):'来源表待核实'},
      ...(item.event_time?[{key:'time',label:'业务时间',children:item.event_time}]:[]),
      ...(item.grain?[{key:'grain',label:'粒度',children:item.grain}]:[]),
      ...(item.dashboards.length?[{key:'dashboards',label:'来源看板',children:item.dashboards.join('、')}]:[]),
      {key:'review',label:'审核理由',children:item.review_reason},
      {key:'release',label:'上架记录',children:`${item.published_by} · ${dateTime(item.published_at)}`},
      {key:'version',label:'版本摘要',children:<code>{item.content_hash.slice(0,16)}</code>},
    ]}/>
    {item.source_sql&&<details className="ec-receipt"><summary>查看上架版本的原 SQL</summary><pre className="code-block ec-directory-sql">{item.source_sql}</pre></details>}
    <details className="ec-receipt"><summary>查看来源证据</summary><ul>{item.evidence.map((ref:Json,index:number)=><li key={index}><code>{ref.path}</code> · {ref.locator} · <code>{ref.sha256.slice(0,12)}</code></li>)}</ul></details>
    <p className="ec-note">目录仅展示口径。实际数值请到{item.origin==='metabase_card'?'来源看板':'来源系统'}查看。</p>
  </Card>;
}

function FamilyTrialDefinition({node,item,nodes,base,onOpen,onTrial}:{
  node:MetricFamilyNode; item:Json; nodes:MetricFamilyNode[]; base?:Json; onOpen:(id:string)=>void; onTrial:()=>void;
}) {
  const upstream=node.depends_on.map(id=>({id,label:nodes.find(source=>source.id===id)?.label||id}));
  const baseRefs:Json[]=base?.evidence??[];
  return <Card className="ec-node-detail" title={<Space>{node.label}<Tag>试算定义</Tag></Space>} extra={<Button onClick={onTrial}>预览与试算</Button>}>
    <p className="ec-definition">{node.description}</p>
    <Descriptions className="metric-rule-details" bordered size="small" column={1} items={[
      {key:'id',label:'指标编码',children:<code>{node.id}</code>},
      {key:'formula',label:'计算公式',children:node.formula},
      {key:'depends',label:'直接上游',children:<Space wrap>{upstream.map(source=><Button key={source.id} type="link" onClick={()=>onOpen(source.id)}>{source.label}</Button>)}</Space>},
      {key:'grain',label:'输出粒度',children:(node.grain==='hour'?'按业务小时':'按业务日')+' · '+node.unit},
      {key:'window',label:'业务窗口',children:node.window==='range'?'所选日期区间':'单个业务日'},
      {key:'version',label:'试算定义摘要',children:<code>{item.content_hash?.slice(0,16)}</code>},
    ]}/>
    {base&&<details className="ec-receipt"><summary>基础口径与来源 · {base.label}</summary>
      <Descriptions className="metric-rule-details" bordered size="small" column={1} items={[
        {key:'base',label:'基础指标',children:<code>{base.id}</code>},
        {key:'table',label:'基础来源表',children:<code>{base.table}</code>},
        {key:'field',label:'基础金额字段',children:<code>{base.measure}</code>},
        {key:'filters',label:'基础过滤规则',children:<MetricFilterRules analysis={base.filter_analysis} legacyFilters={base.filters}/>},
        {key:'time',label:'业务时间 / 快照分区',children:[base.event_time,base.partition_column].filter(Boolean).join(' / ')},
        {key:'hash',label:'基础口径摘要',children:<code>{base.content_hash?.slice(0,16)}</code>},
      ]}/>
      {baseRefs.length>0&&<ul>{baseRefs.map(ref=><li key={ref.path+ref.locator}><code>{ref.path}</code> · {ref.locator}</li>)}</ul>}
    </details>}
  </Card>;
}

type EcommerceProps = {
  mode:Mode;role:string;onMode:(mode:Mode,metricId?:string)=>void;onKnowledge:()=>void;onGovernance?:()=>void;
  onWorkbench?:()=>void;sample?:boolean;workbenchTabs?:React.ReactNode;onReturnToPublished?:()=>void;
  strictCatalog?:boolean;candidateBinding?:CandidateTrialBinding;initialMetricId?:string;
};

export function Ecommerce(props:EcommerceProps) {
  if (props.sample && props.mode === 'catalog') return <div className="metric-workbench ec-workspace">
    {props.workbenchTabs}
    <MetricExampleShowcase key={props.initialMetricId} initialMetricId={props.initialMetricId || 'ec_gmv'}
      onTrial={id=>props.onMode('query',id)} onReturnToPublished={props.onReturnToPublished}/>
  </div>;
  return <EcommercePage {...props}/>;
}

function EcommercePage({mode,role,onMode,onKnowledge,onGovernance,onWorkbench,workbenchTabs,strictCatalog=false,candidateBinding,initialMetricId='ec_gmv'}:EcommerceProps){
  const [catalog,setCatalog]=useState<Json|null>(null),[requestedMetricId,setMetricId]=useState(initialMetricId);
  const [graph,setGraph]=useState<Json|null>(null),[graphError,setGraphError]=useState('');
  const [runs,setRuns]=useState<Json[]>([]),[connection,setConnection]=useState<Json|null>(null);
  const [error,setError]=useState(''),[reload,setReload]=useState(0);
  const [metricSearch,setMetricSearch]=useState('');
  const [catalogSection,setCatalogSection]=useState<'metrics'|'dimensions'>('metrics');
  const definitionRef=useRef<HTMLElement>(null);
  const catalogItems:(Json & {id:string})[]=catalog?.items||[];
  const nodes=catalogFamilyNodes(catalogItems,catalog?.metric_family);
  const familyIds=new Set(nodes.map(node=>node.id));
  const sourceBookmark=strictCatalog&&mode==='catalog'&&initialMetricId.startsWith('mgi_');
  const eligible=sourceBookmark?catalogItems.filter(item=>item.id===initialMetricId):catalogItems;
  const catalogView=metricCatalogView(eligible,requestedMetricId,mode!=='query',mode==='catalog'?metricSearch:'',nodes);
  const explicitMissing=strictCatalog && !metricSearch && !catalogView.items.some(item=>item.id===requestedMetricId);
  const metricId=mode==='query'?initialMetricId:explicitMissing?'':catalogView.selectedId;
  const selected=catalogView.items.find(item=>item.id===metricId);
  const node=nodes.find(item=>item.id===metricId);
  const metrics=catalogView.items.filter(item=>!isSourceReport(item));
  const otherMetrics=metrics.filter(item=>!familyIds.has(item.id)||(mode==='catalog'&&nodes.some(node=>node.id===item.id&&node.kind==='atomic')));
  const reports=catalogView.items.filter(isSourceReport);
  const timeViews=mode==='catalog' ? gmvTimeViews(catalogItems) : [];
  const timeReportIds=new Set(timeViews.flatMap(group=>group.reports.map(report=>report.report_id)));
  const baseline=catalogItems.find(item=>item.id==='ec_gmv' && item.business_status==='approved');
  const hasFamily=nodes.length>0;
  useEffect(()=>{
    let alive=true;
    setCatalog(null); setRuns([]); setConnection(null); setError('');
    function failed(err:Error) {if (alive) setError(err.message)}
    const query=mode==='query'?'?include_family=true':'?include_family=true&include_directory=true';
    api('/catalog'+query).then(value=>{if(alive)setCatalog(value)}).catch(failed);
    if (mode==='query') {
      api('/runs').then((value:Json[])=>{if(alive)setRuns(known=>[...known,...value.filter(row=>!known.some(item=>item.id===row.id))])}).catch(failed);
      api('/connection').then(value=>{if(alive)setConnection(value)}).catch(failed);
    }
    return ()=>{alive=false};
  },[mode,reload]);
  const graphId=selected && mode!=='query' && catalogSection==='metrics'?metricId:'';
  useEffect(()=>{
    let alive=true;
    setGraph(null); setGraphError('');
    if (graphId) api('/graph/'+encodeURIComponent(graphId)).then(value=>{
      if (!alive) return;
      if (value.content_hash!==selected?.content_hash || !value.nodes?.some((entry:Json)=>entry.id===graphId)) {
        setGraphError('依赖图与所选指标或定义版本不一致，请刷新后重查。'); return;
      }
      setGraph({id:graphId,data:value});
    })
      .catch((err:Error)=>{if(alive)setGraphError(err.message)});
    return ()=>{alive=false};
  },[graphId,selected?.content_hash,reload]);
  const rememberReceipt=useCallback((receipt:Json)=>{
    setRuns(previous=>[receipt,...previous.filter(row=>row.id!==receipt.id)].sort((a,b)=>b.created-a.created));
  },[]);
  const evidence=selected?.evidence||[];
  const title={catalog:sourceBookmark?'来源报表详情':'知识与指标',graph:'指标依赖图',query:'电商查询'}[mode];
  function openDefinition(id:string){
    setMetricSearch('');
    setMetricId(id);
    setCatalogSection('metrics');
    requestAnimationFrame(()=>definitionRef.current?.focus());
  }
  function trial(id:string) {onMode('query',id)}
  function select(id:string) {if (mode==='query') trial(id); else setMetricId(id)}
  const metricCards=<div className="ec-metric-grid">{otherMetrics.map(m=><button key={m.id} type="button" aria-label={'选择'+m.label} aria-pressed={metricId===m.id} className={'ec-metric-card '+(metricId===m.id?'selected':'')} onClick={()=>select(m.id)}>
    <span className="ec-metric-name">{m.label}<small>{m.unit}</small></span>{metricBadge(m)}
    <span className="ec-metric-caption">{m.directory_only?(m.dashboards?.join('、')||m.measure):captions[m.id]||m.definition}</span></button>)}</div>;
  const reportButtons=<Space wrap>{reports.map(item=><Button key={item.id} aria-label={'选择'+item.label} aria-pressed={metricId===item.id}
    type={metricId===item.id?'primary':'default'} onClick={()=>setMetricId(item.id)}>{item.label}</Button>)}</Space>;
  const compareReports=reports.some(item=>timeReportIds.has(item.id))&&<Button type="link" onClick={()=>setCatalogSection('dimensions')}>按分析维度对照</Button>;
  return <div className="ec-workspace">
    <div className="page-heading"><div><h1>{title}</h1><p>{mode==='catalog'?'查看来源指标、报表及其分析维度。':'按所选指标预览 SQL，并查看只读试算回执。'}</p></div><Space wrap>
      {onWorkbench&&<Button onClick={onWorkbench}>返回指标工作台</Button>}
      {mode==='query'&&!onWorkbench&&<Button onClick={()=>onMode('catalog',metricId)}>返回知识与指标</Button>}
      {mode==='catalog'&&onGovernance&&<Button onClick={onGovernance}>全部来源明细</Button>}
      <Button onClick={onKnowledge}>查看资料</Button><Button onClick={()=>setReload(value=>value+1)}>刷新</Button></Space></div>
    {workbenchTabs}
    {mode==='catalog'&&!sourceBookmark&&<Segmented className="ec-catalog-section-switch" aria-label="知识与指标内容" value={catalogSection} onChange={value=>setCatalogSection(String(value) as 'metrics'|'dimensions')} options={[{value:'metrics',label:'指标口径'},{value:'dimensions',label:'分析维度'}]}/>}
    {mode==='catalog'&&!sourceBookmark&&catalogSection==='metrics'&&<div className="ec-catalog-filter"><label htmlFor="ec-metric-search">指标查询</label><Input id="ec-metric-search" aria-label="指标查询" placeholder="搜索指标、报表名称或编码" allowClear value={metricSearch} onChange={e=>setMetricSearch(e.target.value)}/><span className="ec-note" role="status">{catalog?`${metrics.length} 个指标 · ${reports.length} 张来源报表`:'正在加载指标'}</span></div>}
    {mode==='catalog'&&catalogSection==='dimensions'&&<>
      {baseline && timeViews.length>0 && <GmvTimeViews baseline={baseline} views={timeViews} onOpen={openDefinition}/>}
      <AnalysisDimensions/>
    </>}
    {error&&<Alert className="ec-alert" type="error" showIcon title={error}/>}
    {mode==='catalog'&&catalogSection==='dimensions'?null:!catalog?(!error&&<Spin/>):<>
      {mode==='catalog'&&explicitMissing&&<Alert type="warning" showIcon title="此指标版本当前不可见" description="请回到指标工作台核对来源权限或上下架记录。"/>}
      {mode==='catalog'&&!explicitMissing&&!catalogView.items.length&&<Empty description={metricSearch.trim()?'没有匹配的指标或来源报表，请修改关键词。':'暂无可展示的指标或来源报表。'}/>}
      {candidateBinding?null:mode==='query'&&hasFamily?<div className="ec-query-picker" role="group" aria-label="选择试算指标">
        {[...nodes,...otherMetrics].map(item=><Button key={item.id} aria-label={'选择'+item.label} aria-pressed={item.id===metricId} type={item.id===metricId?'primary':'default'} onClick={()=>select(item.id)}>{item.label}</Button>)}
      </div>:otherMetrics.length>0&&(mode==='catalog'&&hasFamily?<details className="ec-catalog-disclosure" open={!!metricSearch.trim()||!!selected&&!node&&!isSourceReport(selected)}>
        <summary>其他指标 <small>{otherMetrics.length}</small></summary>{metricCards}</details>:metricCards)}
      {mode==='catalog'&&!sourceBookmark&&reports.length>0&&(hasFamily?<details className="ec-catalog-disclosure ec-source-reports" open={!!metricSearch.trim()||!!selected&&isSourceReport(selected)}>
        <summary><span>来源报表</span> <small>{reports.length}</small></summary>{compareReports}{reportButtons}</details>:
        <section className="ec-source-reports" aria-label="来源报表"><div className="ec-report-heading"><h2>来源报表</h2>{compareReports}</div>{reportButtons}</section>)}
      {mode==='catalog'&&catalogView.pendingCount>0&&<p className="ec-note">另有 {catalogView.pendingCount} 项待确认口径，可在指标治理中查看。</p>}
      {selected&&mode==='catalog'&&<section ref={definitionRef} tabIndex={-1} aria-label={(node?.label||selected.label)+'详情'} className="ec-current-definition">
      {selected.directory_only&&<DirectoryMetricDetails item={selected}/>}
      {node&&node.kind!=='atomic'&&<FamilyTrialDefinition node={node} item={selected} nodes={nodes}
        base={catalogItems.find(item=>item.id===(selected.base_metric_id||nodes.find(source=>source.kind==='atomic')?.id))} onOpen={openDefinition} onTrial={()=>trial(metricId)}/>}
      {!selected.directory_only&&(!node||node.kind==='atomic')&&<Card title={<Space>{selected.label}{tag(selected.business_status)}</Space>} extra={<Space><Button type="primary" onClick={()=>onMode('query',metricId)}>预览与试算</Button></Space>}>
        <p className="ec-definition">{node?.description||selected.definition}</p>
        <Tabs items={[
          {key:'definition',label:'定义与映射',children:<>
            <Descriptions className="metric-rule-details" bordered size="small" column={1} items={[{key:'id',label:'指标编码',children:<code>{selected.id}</code>},...(node?[{key:'formula',label:'计算公式',children:node.formula}]:[]),{key:'table',label:'当前语义来源表',children:<code>{selected.table}</code>},{key:'field',label:'计算字段',children:<code>{selected.measure}</code>},{key:'date',label:'业务时间 / 快照分区',children:`${selected.event_time} / ${selected.partition_column}`},
              {key:'filters',label:'当前过滤规则',children:<MetricFilterRules analysis={selected.filter_analysis} legacyFilters={selected.filters}/>},
              {key:'version',label:'语义版本摘要',children:<code>{selected.content_hash?.slice(0,16)}</code>}]}/>
            <ul className="ec-limitations">{selected.limitations?.map((x:string)=><li key={x}>{x}</li>)}</ul>
            {selected.alternatives?.length>0&&<Table rowKey="id" scroll={{x:500}} pagination={false} dataSource={selected.alternatives} columns={[{title:'来源选择',dataIndex:'label'},{title:'统计粒度',dataIndex:'grain'},{title:'时间依据',dataIndex:'time'}]}/>}
          </>},
          {key:'evidence',label:'来源证据',children:<Table rowKey="locator" pagination={false} dataSource={evidence} columns={[{title:'来源文件',dataIndex:'path',render:(v:string)=><code>{v}</code>},{title:'定位',dataIndex:'locator'},{title:'内容摘要',dataIndex:'sha256',render:(v:string)=><code>{v.slice(0,12)}</code>}]}/>},
          {key:'review',label:'审核状态',children:<><Alert type="info" showIcon title="来源确认、技术核验与发布分别记录" description="首批指标由助手受托核查。试算完成不会自动批准口径，也不会修改历史确认文件。"/><Descriptions column={1} items={[{key:'business',label:'历史业务状态',children:tag(selected.business_status)},{key:'reviewer',label:'审核安排',children:selected.reviewer},{key:'technical',label:'技术状态',children:'等待逐项独立对账'},{key:'publication',label:'正式发布',children:'尚未发布'}]}/></>},
        ]}/>
      </Card>}
      </section>}
      {graphId&&<>{graphError?<Alert type="warning" title={graphError}/>:graph&&graph.id===graphId&&graph.data.content_hash===selected?.content_hash?
        <Card title={`${selected?.label} · 指标依赖与证据`} extra={<Tag>{selected?.directory_only?'目录上架版本':node&&node.kind!=='atomic'?'分层试算定义':'本地语义版本'}</Tag>}><CatalogDependencyGraph data={graph.data} focusId={selected?.id} eventTime={selected?.event_time}/></Card>:<Spin/>}</>}
      {mode==='query'&&(selected&&!selected.directory_only?<EcommerceTrial key={`${metricId}/${selected.content_hash}/${node?.window}/${hasFamily}/${reload}`} item={selected} node={node} hasFamily={hasFamily}
        defaults={catalog.defaults} canRun={['admin','reviewer'].includes(role)} connection={connection} runs={runs} onReceipt={rememberReceipt} candidateBinding={candidateBinding}/>:
        <Alert type="warning" showIcon title="当前目录没有这个指标的试算入口" description={<code>{metricId}</code>}/>)}
    </>}
  </div>;
}


function GmvTimeViews({baseline,views,onOpen}:{baseline:Json;views:TimeView[];onOpen:(id:string)=>void}){
  return <Card className="ec-time-views" title="GMV 的时间分析" extra={<Button onClick={()=>onOpen(baseline.id)}>查看基础指标</Button>}>
    <div className="ec-time-baseline"><strong>{baseline.label}</strong>
      <span>业务时间 <code>{baseline.event_time}</code>，度量 <code>{baseline.aggregation}({baseline.measure})</code>，订单过滤 <code>{baseline.filters?.join(' AND ') || '无'}</code>。</span>
    </div>
    {views.map(group=><section className="ec-time-group" key={group.family} aria-label={group.title}>
      <div className="ec-report-heading"><h3>{group.title}</h3><span className="ec-note">{group.comparison}</span></div>
      <p className="ec-time-scope">{group.scope}</p>
      {group.family==='order_fee' && new Set(group.reports.map(r=>r.perspective)).size>1 &&
        <p className="ec-note">当日与分小时共用这套订单口径。可在同一取数时点对照当日总额与今日各小时合计。</p>}
      <ul className="ec-time-list">{group.reports.map(report=><li key={report.report_id}>
        <div className="ec-report-heading"><strong>{report.perspective}</strong>
          <Button type="link" aria-label={`查看${report.label}来源口径`} onClick={()=>onOpen(report.report_id)}>{report.label}</Button></div>
        {report.window&&<p>{report.window}</p>}
        {report.source_changed&&<p className="ec-note">当前对照使用上架版本，采集来源已有更新。</p>}
      </li>)}</ul>
    </section>)}
  </Card>;
}

function AnalysisDimensions(){
  const [model,setModel]=useState<Json|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true),[search,setSearch]=useState('');
  useEffect(()=>{
    let alive=true;
    fetch('/api/ontology/model',{credentials:'same-origin'})
      .then(async response=>{const value=await response.json();if(!response.ok)throw new Error(value.detail||'分析维度读取失败');return value})
      .then(value=>{if(alive)setModel(value)})
      .catch((reason:any)=>{if(alive)setError(reason.message||'分析维度读取失败')})
      .finally(()=>{if(alive)setLoading(false)});
    return()=>{alive=false};
  },[]);
  const rows=analysisDimensionRows(model?.fine_catalog||[],(model?.fine_catalog||[]).filter((item:Json)=>item.asset_type==='entity'))
    .filter(item=>(item.label+' '+item.id+' '+item.entity_label+' '+item.mapping_table+' '+item.mapping_field).toLowerCase().includes(search.trim().toLowerCase()));
  const columns=[
    {title:'分析维度',dataIndex:'label'},
    {title:'语义标识',dataIndex:'id',render:(value:string)=><code>{value}</code>},
    {title:'关联业务对象',dataIndex:'entity_label'},
    {title:'来源表',dataIndex:'mapping_table',render:(value:string)=>value==='未登记'?value:<code>{value}</code>},
    {title:'来源字段',dataIndex:'mapping_field',render:(value:string)=>value==='未登记'?value:<code>{value}</code>},
  ];
  return <Card className="analysis-dimension-catalog" title="业务对象维度">
    {error&&<Alert type="error" showIcon title={error}/>}
    <Input allowClear aria-label="搜索分析维度" placeholder="搜索维度名称、对象、表或字段" value={search} onChange={event=>setSearch(event.target.value)}/>
    {loading?<Spin/>:!rows.length?<Empty description={search?'没有匹配的分析维度':'当前来源没有可展示的电商分析维度'}/>:<>
      <Table<Json> style={{marginTop:12}} size="small" rowKey="id" dataSource={rows} pagination={{pageSize:12,showSizeChanger:false}} scroll={{x:760}}
        expandable={{expandedRowRender:item=><>
          <p>{item.definition?.description||'来源未提供维度说明；当前只展示显式登记的对象和物理映射。'}</p>
          <Descriptions size="small" column={1} items={[
            {key:'status',label:'来源状态',children:'来源声明 / 待核验'},
            {key:'evidence',label:'证据定位',children:item.evidence?.map((ref:Json,index:number)=><div key={index}><code>{ref.path}</code> · {ref.locator} · 摘要 <code>{String(ref.sha256||'').slice(0,12)}</code></div>)},
          ]}/>
        </>}}
        columns={columns}/>
    </>}
  </Card>;
}
