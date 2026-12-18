import React, {useEffect, useRef, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Form, Input, Space, Spin, Table, Tag, theme} from 'antd';
import * as echarts from 'echarts/core';
import {LineChart} from 'echarts/charts';
import {GridComponent, TooltipComponent} from 'echarts/components';
import {CanvasRenderer} from 'echarts/renderers';
import type {MetricFamilyNode} from './metricCatalogView';
import {bindTrialPreview, displayHour, ecommerceApi as api, ecommerceDateTime as dateTime, trialElapsed,
  trialRequest, verifyTrialReceipt, sameTrialBinding, type CandidateTrialBinding, type TrialDates, type TrialPreview} from './ecommerceTrialView';

echarts.use([LineChart,GridComponent,TooltipComponent,CanvasRenderer]);
type Json=Record<string,any>;
type ReceiptTarget={id:string;plan:Json;revision:number};
const activeStates=new Set(['queued','running','cancel_requested']);
const stateLabels:Record<string,string>={queued:'排队中',running:'试算中',succeeded:'试算完成',failed:'试算失败',cancelled:'已取消',cancel_requested:'正在请求停止',outcome_unknown:'远端状态待核查',stale:'来源已变化'};
const stateTag=(state:string)=><Tag color={state==='succeeded'?'green':['failed','outcome_unknown'].includes(state)?'red':undefined}>{stateLabels[state]||state}</Tag>;
const valueCell=(value:unknown)=>value===null?<Tag>NULL</Tag>:<span className="number">{value===undefined?'—':String(value)}</span>;

export function Trend({rows,unit,hourly=false}:{rows:Json[];unit:string;hourly?:boolean}) {
  const container=useRef<HTMLDivElement>(null), chart=useRef<echarts.EChartsType|null>(null);
  const {token}=theme.useToken();
  useEffect(()=>{
    if (!container.current) return;
    const instance=echarts.init(container.current);
    chart.current=instance;
    const observer=new ResizeObserver(()=>instance.resize()); observer.observe(container.current);
    return ()=>{observer.disconnect(); chart.current=null; instance.dispose()};
  },[]);
  useEffect(()=>{
    const {colorPrimary:line,colorText:ink,colorTextSecondary:muted,colorBgContainer:paper,colorBorderSecondary:border}=token;
    chart.current?.setOption({color:[line],textStyle:{color:ink,fontFamily:token.fontFamily,fontSize:13},grid:{left:65,right:20,top:30,bottom:32},
      tooltip:{trigger:'axis',renderMode:'richText',backgroundColor:paper,borderColor:border,textStyle:{color:ink},axisPointer:{lineStyle:{color:muted}},formatter:(params:any)=>{
        const row=rows[params[0]?.dataIndex];
        return row?`${row.business_date}${hourly?' '+displayHour(row.business_hour)+' 时':''}\n${row.value??'NULL'} ${unit}`:'';
      }},
      xAxis:{type:'category',axisLine:{lineStyle:{color:muted}},axisLabel:{color:muted},data:rows.map(r=>hourly?displayHour(r.business_hour):r.business_date),boundaryGap:false},
      yAxis:{type:'value',name:unit,scale:true,axisLabel:{color:muted},nameTextStyle:{color:muted},splitLine:{lineStyle:{color:border,type:'dashed'}}},
      series:[{type:'line',data:rows.map(r=>r.value==null?null:Number(r.value)),connectNulls:false,symbol:'circle',symbolSize:7,itemStyle:{color:line,borderColor:paper,borderWidth:2},lineStyle:{width:2},areaStyle:{opacity:.06}}]});
  },[rows,unit,hourly,token]);
  return <div ref={container} className="ec-trend" role="img" aria-label={hourly?'按业务小时的指标趋势图':'按业务日期的指标趋势图'}/>;
}

function TrialReceipt({run,node}:{run:Json;node?:MetricFamilyNode}) {
  const {plan}=run, request=plan.request;
  const result=run.state==='succeeded'?run.result:null;
  const rows:Json[]=result?.rows??[];
  const hourly=node?.grain==='hour'||rows.some(row=>'business_hour' in row);
  const comparison=plan.metric_id==='ec_gmv_day_change_rate'||rows.some(row=>'comparison_reason' in row);
  const unit=result?.unit??plan.unit??node?.unit;
  const dates=request.start===request.end?request.start:`${request.start} 至 ${request.end}`;
  const columns=[{title:'业务日期',dataIndex:'business_date'},
    ...(hourly?[{title:'业务小时',dataIndex:'business_hour',render:displayHour}]:[]),
    {title:`${plan.label}（${unit}）`,dataIndex:'value',render:valueCell},
    ...(comparison?[{title:'本日金额（元）',dataIndex:'current_value',render:valueCell},
      {title:'前日金额（元）',dataIndex:'previous_value',render:valueCell},
      {title:'环比说明',dataIndex:'comparison_reason',render:valueCell}]:[]),
    {title:comparison?'本日来源行数':'来源行数',dataIndex:'source_rows',render:valueCell},
    {title:comparison?'本日空值行数':'空值行数',dataIndex:'null_values',render:valueCell},
    ...(comparison && rows.some(row=>'previous_source_rows' in row)?[
      {title:'前日来源行数',dataIndex:'previous_source_rows',render:valueCell},
      {title:'前日空值行数',dataIndex:'previous_null_values',render:valueCell}]:[])];
  return <>
    <div className="ec-receipt-title"><strong>{plan.label}</strong><code>{plan.metric_id}</code>{stateTag(run.state)}</div>
    <dl className="ec-run-facts">
      <div><dt>业务日期</dt><dd>{dates}</dd></div>
      <div><dt>快照分区</dt><dd>{plan.partition_column && <code>{plan.partition_column} = </code>}{request.partition}</dd></div>
      <div><dt>执行耗时</dt><dd>{trialElapsed(run)}</dd></div>
      <div><dt>来源表</dt><dd><code>{plan.table||plan.tables?.join('、')||'—'}</code></dd></div>
      <div><dt>运行编号</dt><dd><code>{run.id}</code></dd></div>
    </dl>
    {activeStates.has(run.state)&&<Alert type="info" showIcon title="数仓试算进行中"/>}
    {run.error&&<Alert type="error" showIcon title={run.error}/>}
    {result&&<>
      <Tag>{plan.data_source==='demo'?'合成订单 · DuckDB':'试算结果'} · 未正式发布</Tag>
      {(result.warnings??[]).map((warning:string)=><Alert key={warning} className="ec-alert" type="warning" title={warning}/>)}
      {rows.length>0?<><Table<Json> className="ec-trial-table" size="small" rowKey={row=>hourly?`${row.business_date}-${displayHour(row.business_hour)}`:row.business_date}
        pagination={false} dataSource={rows} columns={columns} scroll={{x:comparison?900:hourly?520:440}}/>
        {(rows.length>1||node?.window!=='single_day')&&<Trend rows={rows} unit={unit} hourly={hourly}/>}</>:<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="所选分区及日期无数据，未补零。"/>}
    </>}
    <details className="ec-receipt ec-executed-sql"><summary>查看 SQL、版本与执行信息</summary>
      <Descriptions size="small" column={1} items={[
        {key:'hash',label:'语义摘要',children:<code>{plan.content_hash}</code>},
        ...(plan.plan_hash?[{key:'plan',label:'计划摘要',children:<code>{plan.plan_hash}</code>}]:[]),
        {key:'time',label:'开始 / 结束',children:`${dateTime(run.started)} / ${dateTime(run.finished)}`},
        {key:'zone',label:'业务时区',children:plan.timezone}]}/>
      {plan.sql&&<pre aria-label="回执 SQL" className="code-block">{plan.sql}</pre>}
    </details>
  </>;
}

export function EcommerceTrial({item,node,hasFamily,defaults,canRun,connection,runs,onReceipt,candidateBinding}:{
  item:Json; node?:MetricFamilyNode; hasFamily:boolean; defaults:TrialDates; canRun:boolean; connection:Json|null;
  runs:Json[]; onReceipt:(receipt:Json)=>void; candidateBinding?:CandidateTrialBinding;
}) {
  const [form]=Form.useForm<TrialDates>();
  const [bound,setBound]=useState<TrialPreview|null>(null),[target,setTarget]=useState<ReceiptTarget|null>(null),[run,setRun]=useState<Json|null>(null);
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[readError,setReadError]=useState('');
  const revision=useRef(0), inFlight=useRef(false);
  const window=node?.window??'range', singleDay=window==='single_day';
  const trialAllowed=canRun && (node?.can_trial??item.can_trial) && item.can_trial!==false;
  const active=!!run && activeStates.has(run.state);
  const plan=bound?.plan;
  const history=runs.filter(row=>row.plan?.metric_id===item.id && sameTrialBinding(candidateBinding,row.plan?.request?.candidate_binding));
  useEffect(()=>()=>{revision.current++},[]);
  useEffect(()=>{
    if (!target) return;
    let alive=true, timer:ReturnType<typeof setTimeout>;
    const current=()=>alive && revision.current===target.revision;
    async function read(selection:ReceiptTarget) {
      try {
        const value=await api('/runs/'+encodeURIComponent(selection.id));
        if (!current()) return;
        const receipt=verifyTrialReceipt(selection.id,selection.plan,value);
        setRun(receipt); setReadError(''); onReceipt(receipt);
        if (activeStates.has(receipt.state)) timer=setTimeout(()=>read(selection),1000);
      } catch (err) {
        if (current()) {setRun(null); setReadError(err instanceof Error?err.message:'回执读取失败。')}
      }
    }
    void read(target);
    return ()=>{alive=false;clearTimeout(timer)};
  },[target,onReceipt]);

  function resetTrial() {
    revision.current++; inFlight.current=false;
    setBound(null); setTarget(null); setRun(null); setBusy(''); setError(''); setReadError('');
  }
  async function perform(action:string, task:(version:number)=>Promise<void>) {
    if (inFlight.current) return;
    const version=revision.current;
    inFlight.current=true; setBusy(action); setError('');
    try {await task(version)}
    catch(err) {if (version===revision.current) setError(err instanceof Error?err.message:'请补全日期。')}
    finally {if (version===revision.current) {inFlight.current=false;setBusy('')}}
  }
  function preview() {
    if (inFlight.current) return;
    resetTrial();
    void perform('preview',async version=>{
      const dates=await form.validateFields();
      if (version!==revision.current) return;
      const request=trialRequest(item.id,window,dates,candidateBinding);
      const response=await api('/preview','POST',request);
      if (version===revision.current) setBound(bindTrialPreview(request,response,item.content_hash,hasFamily));
    });
  }
  function execute() {
    const submission=bound?.submission;
    if (!trialAllowed || !bound || !submission || target) return;
    void perform('execute',async version=>{
      const created=await api('/query','POST',submission);
      if (version!==revision.current) return;
      if (!created?.id) throw new Error('服务未返回运行编号，请检查最近试算。');
      setTarget({id:created.id,plan:bound.plan,revision:version});
    });
  }
  function openHistory(row:Json) {
    resetTrial();
    form.setFieldsValue(row.plan.request);
    setTarget({id:row.id,plan:row.plan,revision:revision.current});
  }
  function cancel() {
    if (!target || !active || !canRun) return;
    void perform('cancel',async version=>{
      await api('/runs/'+encodeURIComponent(target.id)+'/cancel','POST');
      if (version===revision.current) setTarget({...target});
    });
  }
  return <>
    <Card className="ec-query-card" title={<span>{node?.label||item.label} · 试算</span>} extra={<Tag>{connection==null?'连接状态待核实':connection.demo?'本地合成数据 · DuckDB':connection.configured?'已发现电商连接':'连接待配置'}</Tag>}>
      <p className="ec-query-scope"><code>{item.id}</code><span>{node?.grain==='hour'?'按业务小时':'按业务日期'} · {node?.unit||item.unit}</span></p>
      {connection?.demo&&<p className="ec-note">仅支持 GMV 系列。每个快照包含最近 31 天的合成订单，不连接企业数仓。</p>}
      {candidateBinding&&<p className="ec-note">当前来源版本 <code>{candidateBinding.content_hash.slice(0,16)}</code>{candidateBinding.standard_id&&<> · 已治理指标第 {candidateBinding.standard_version} 版</>}</p>}
      <Form form={form} layout="vertical" initialValues={defaults} onValuesChange={resetTrial}>
        <div className="ec-query-fields">
          <Form.Item name="start" label={singleDay?'业务日期':'业务开始日期'} rules={[{required:true,message:'请选择业务日期'}]}><Input type="date"/></Form.Item>
          {!singleDay&&<Form.Item name="end" label="业务结束日期" rules={[{required:true,message:'请选择业务结束日期'}]}><Input type="date"/></Form.Item>}
          <Form.Item name="partition" label="快照分区日期" rules={[{required:true,message:'请选择快照分区日期'}]}><Input type="date"/></Form.Item>
        </div>
      </Form>
      <p className="ec-note ec-window-note">{singleDay?(node?.kind==='composite'?'选一个已完成业务日，同一快照内与前一自然日比较。':'选一个已完成业务日和一个快照分区。'):'最多 31 个业务日，使用一个快照分区。'}</p>
      {error&&<Alert className="ec-alert" type="error" showIcon title={error}/>}
      <Space wrap><Button type="primary" loading={busy==='preview'} disabled={!!busy} onClick={preview}>预览 SQL</Button>
        <Button loading={busy==='execute'} disabled={!trialAllowed||!bound?.submission||!!busy||!!target} onClick={execute}>执行只读试算</Button>
        {active&&canRun&&<Button loading={busy==='cancel'} disabled={!!busy||run?.state==='cancel_requested'} onClick={cancel}>停止试算</Button>}</Space>
      {!canRun&&<p className="ec-note">当前身份可预览 SQL，执行试算需要审核人权限。</p>}
      {plan&&<div className="ec-plan"><Alert type={plan.can_trial?'info':'warning'} showIcon title={plan.can_trial?'计划已生成 · '+plan.label:'该指标暂不能试算'} description={plan.limitations?.join(' ')}/>
        {plan.sql&&<pre aria-label="预览 SQL 内容" className="code-block">{plan.sql}</pre>}
        <span className="ec-note">口径摘要 <code>{plan.content_hash.slice(0,16)}</code>{plan.plan_hash&&<> · 计划摘要 <code>{plan.plan_hash.slice(0,16)}</code></>}</span></div>}
    </Card>
    <Card title="结果与查询回执" className="ec-trial-receipt">
      {run?<TrialReceipt run={run} node={node}/>:readError&&target?<Alert type="error" showIcon title={readError} action={<Button size="small" onClick={()=>{setReadError('');setTarget({...target})}}>重新读取回执</Button>}/>
        :target?<Space><Spin size="small"/>正在读取试算回执</Space>:<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="预览 SQL 并执行试算后，可在这里查看回执。"/>}
    </Card>
    <Card className="ec-history" title="最近试算"><Table<Json> rowKey="id" size="small" pagination={false} dataSource={history} scroll={{x:440}}
      locale={{emptyText:'该指标暂无试算记录'}} columns={[{title:'指标',render:(_,row)=>row.plan.label},{title:'状态',dataIndex:'state',render:stateTag},
        {title:'创建时间',dataIndex:'created',render:dateTime},{title:'回执',render:(_,row)=><Button size="small" disabled={row.state==='stale'} onClick={()=>openHistory(row)}>查看</Button>}]}/></Card>
  </>;
}
