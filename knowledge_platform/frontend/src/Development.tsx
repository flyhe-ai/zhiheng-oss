import React,{useEffect,useMemo,useState} from 'react';
import {Alert,Button,Card,Checkbox,Descriptions,Form,Input,Popconfirm,Space,Steps,Table,Tabs,Tag} from 'antd';
import {ModelCanvas} from './Ontology';
import {DevelopmentBasis} from './DevelopmentBasis';
import {CandidateOverview} from './CandidateOverview';
type Json=Record<string,any>;
async function api(path:string,body?:Json,method?:string){
 const r=await fetch('/api/development'+path,{method:method||(body?'POST':'GET'),headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});
 const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==='string'?d.detail:'输入不符合要求');return d;
}
const names:Json={prepared:'上下文已准备',generating:'模型生成中',generated:'方案已生成',ontology_generated:'本体候选已生成',blocked:'待澄清或补证',failed:'生成失败',validated:'样例验证通过',validation_failed:'验证未通过',candidate_registered:'已登记待审候选'};
const ontologySourceOptions=[
 {label:'DWD · 订单商品明细',value:'ec:dwd_ec.dwd_trade_df_order_sku_detail'},
 {label:'DWS · 订单详情宽表',value:'ec:dws_ec.dws_trade_order_detail'},
];
const excludedOntologyTables=['ec:dwd_ec.dwd_trade_df_order_detail'];
export function Development({role,initialRequirement,onQuery,onReview,configurationOnly=false}:{configurationOnly?:boolean,role:string,initialRequirement?:string,onQuery?:(metricId:string)=>void,onReview:(batch:string)=>void}){
 const [model,setModel]=useState<Json|null>(null),[runs,setRuns]=useState<Json[]>([]),[run,setRun]=useState<Json|null>(null);
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[tab,setTab]=useState('plan'),[selected,setSelected]=useState<Json|null>(null);
 const [configOpen,setConfigOpen]=useState(false),[configForm]=Form.useForm();
 const [requirementForm]=Form.useForm();
 const [pendingAction,setPendingAction]=useState('');
 const [ontologyEntity,setOntologyEntity]=useState<string>();
 const canWrite=['admin','reviewer','agent'].includes(role);
 const autoOntologyEnabled=model?.auto_ontology_enabled===true;
 const confirmedGmvAvailable=run?.assessment?.selected_metric?.id==='ec_gmv'||run?.context?.metric?.id==='ec_gmv'
  ||(run?.assessment?.status==='ready'&&/(?:GMV|成交额|商品成交金额)/i.test(run?.request?.requirement||''));
 async function refresh(){const value=await api('/model');setModel(value);configForm.setFieldsValue({base_url:value.base_url||'',model:value.model||''});if(!configurationOnly)setRuns((await api('/runs')).items)}
 useEffect(()=>{refresh().catch(e=>setError(e.message))},[]);
 async function action(kind:string){if(!run)return;setPendingAction(kind);setBusy(true);setError('');try{const result=await api('/runs/'+run.id+'/'+kind,kind==='warehouse-retry'?{expected_started:run.warehouse_validation.started}:{});setRun(result);setTab(['warehouse-validate','warehouse-retry'].includes(kind)?'warehouse':kind==='validate'?'validation':kind==='generate'&&result.ontology?'ontology':tab);await refresh()}catch(e:any){setError(e.message);setRun(await api('/runs/'+run.id))}finally{setBusy(false);setPendingAction('')}}
 useEffect(()=>{if(!busy||!run)return;const t=setInterval(()=>api('/runs/'+run.id).then(setRun).catch(()=>{}),1500);return()=>clearInterval(t)},[busy,run?.id]);
 const graph=useMemo(()=>{
  if(!run?.ontology)return {nodes:[],edges:[]};
  const terms=run.ontology.semantic_layer.terms;
  const nodes:Json[]=run.mode==='ontology_only'?[]:[{id:'metric:ec_gmv',label:'电商 GMV',kind:'metric'}],edges:Json[]=[];
  terms.forEach((t:Json)=>{nodes.push({id:t.id,label:t.name,kind:'type',detail:t});t.columns_attributes.forEach((a:Json)=>{nodes.push({id:a.id,label:a.name,kind:'property',detail:a});edges.push({id:'attr:'+a.id,source:t.id,target:a.id,label:'具有属性'})})});
  (run.plan?.relations||[]).forEach((r:Json,i:number)=>{if(nodes.some(n=>n.id===r.source_id)&&nodes.some(n=>n.id===r.target_id))edges.push({id:'rel:'+i,source:r.source_id,target:r.target_id,label:({aggregates_to:'金额汇总候选',business_time_for:'业务时间候选',filters:'过滤条件候选',snapshot_for:'快照来源候选'} as Json)[r.predicate]||r.predicate,detail:r})});
  return {nodes,edges};
 },[run?.ontology,run?.plan,run?.mode]);
 const step=!run?0:run.mode==='ontology_only'?(run.state==='prepared'?1:['generating','ontology_generated'].includes(run.state)?2:3)
  :run.state==='prepared'||run.state==='blocked'?1:['generating','failed','generated'].includes(run.state)?2:['validated','validation_failed','candidate_registered'].includes(run.state)?3:0;
 const configurationForm=<Card title="连接兼容模型网关" style={{marginTop:18}}><p>{model?.persistent_storage_available?'Key 会安全保存在本机 macOS 钥匙串；服务重启后自动恢复，不会写入页面、数据库或本地配置文件。':'当前系统钥匙串不可用，Key 仅保留在服务进程内存，重启后需重新配置。'}</p><Form form={configForm} layout="vertical" initialValues={{base_url:'',model:''}} onFinish={async v=>{setBusy(true);try{setModel(await api('/model',v));configForm.setFieldValue('api_key','');setConfigOpen(false);setError('')}catch(e:any){setError(e.message)}finally{setBusy(false)}}}>
   <Form.Item name="base_url" label="模型 Base URL（在服务端设置 ZHOSS_MODEL_BASE_URL）" rules={[{required:true}]}><Input/></Form.Item>
   <Form.Item name="model" label="模型标识" rules={[{required:true}]}><Input/></Form.Item>
   <Form.Item name="api_key" label="模型 API Key" rules={[{required:true}]}><Input.Password autoComplete="off"/></Form.Item>
   <Space wrap><Button type="primary" htmlType="submit" loading={busy}>保存模型配置</Button>{model?.configured&&<Popconfirm title="删除本机已保存的模型 Key？" onConfirm={async()=>{setBusy(true);try{setModel(await api('/model',undefined,'DELETE'));setError('')}catch(e:any){setError(e.message)}finally{setBusy(false)}}}><Button danger disabled={busy}>清除已保存 Key</Button></Popconfirm>}</Space>
  </Form></Card>;
 if(configurationOnly)return <section style={{marginTop:22}}><h2>模型配置</h2>{error&&<Alert type="error" title={error}/>}<p>{model?.configured?'已配置 · '+model.model:'尚未配置模型'}</p>{role==='admin'?configurationForm:<p>请由管理员配置模型连接。</p>}</section>;
 return <div className="onto-workspace development-workspace">
  <div className="page-heading"><div><div className="eyebrow">EVIDENCE → PLAN → DEVELOP → VERIFY</div><h1>需求开发工作台</h1><p>先整理需求和证据，再按需生成草稿；人工确认始终是入口。</p></div>{autoOntologyEnabled&&role==='admin'&&<Button onClick={()=>setConfigOpen(!configOpen)}>可选：配置自动草拟</Button>}</div>
  {error&&<Alert type="error" showIcon title={error} closable onClose={()=>setError('')}/>}
  {!autoOntologyEnabled&&<Alert type="info" showIcon title="Auto Ontology 已暂停接入" description="可继续整理需求与来源证据、人工建模和审核发布。已有抽取结果仅作为历史记录保留；通用模型配置仍用于文档抽取和问答。"/>}
  {autoOntologyEnabled&&<Alert type={model?.configured?'success':'info'} showIcon title={model?.configured?'自动草拟已配置 · '+model.model:'人工模式可直接使用'} description="不配置模型也可以整理需求、查看证据、生成待审记录和运行人工核对。只有点击自动草拟时才会调用模型，不会发布数仓任务或写入正式图谱。"/>}
  {configOpen&&configurationForm}
   <Card title="1. 描述数据开发需求" style={{marginTop:18}}>
   <Form form={requirementForm} layout="vertical" initialValues={{requirement:initialRequirement||'开发电商 GMV 日汇总，沿用已确认口径；按订单时间归日，商品行金额汇总，不扣退款，不额外限定已支付，保留原订单类型过滤。',start:'2026-11-10',end:'2026-11-10',partition:'2026-11-11',source_tables:ontologySourceOptions.map(x=>x.value)}} onFinish={async v=>{setBusy(true);setError('');try{const result=await api('/runs',{...v,excluded_tables:excludedOntologyTables,idempotency_key:crypto.randomUUID()});setRun(result);setTab('basis');await refresh()}catch(e:any){setError(e.message)}finally{setBusy(false)}}}>
    <Form.Item name="requirement" label="业务需求" rules={[{required:true}]}><Input.TextArea rows={3} maxLength={3000}/></Form.Item>
    <details className="development-advanced"><summary>高级范围（默认沿用电商 DWD / DWS 口径）</summary><div className="development-date-fields">{[['start','业务开始日期'],['end','业务结束日期'],['partition','快照分区']].map(([key,label])=><Form.Item key={key} name={key} label={label} rules={[{required:true}]}><Input type="date"/></Form.Item>)}</div><Form.Item name="source_tables" label="参考数据范围" rules={[{required:true,message:'至少选择一张 DWD/DWS 表'}]}><Checkbox.Group options={ontologySourceOptions}/></Form.Item><p className="muted">本轮按 DWD/DWS 生成候选；`dwd_ec.dwd_trade_df_order_detail` 已固定排除。DIM/ODS 只作为后续证据参考，不直接成为本轮目标事实表。</p></details>
    <Space wrap><Button type="primary" htmlType="submit" disabled={!canWrite||busy} loading={busy&&!pendingAction}>开始人工分析并显示依据</Button></Space><p className="muted">这一步不调用模型、不查询数仓，只整理范围和证据。</p>
   </Form>
  </Card>
  {run&&<>
   <Card style={{marginTop:18}} title={<Space wrap><span>本次开发流程</span><Tag color={run.state==='validated'?'green':run.state==='blocked'||run.state==='validation_failed'?'gold':'blue'}>{names[run.state]}</Tag>{run.warehouse_validation&&<Tag color={run.warehouse_validation.passed?'green':'gold'}>真实对账 · {({passed:'通过',running:'运行中',different:'存在差异',no_data:'无数据',failed:'失败',outcome_unknown:'状态待核查'} as Json)[run.warehouse_validation.status]}</Tag>}</Space>}>
    <Steps size="small" current={step} items={(run.mode==='ontology_only'?['需求与依据','可选本体草稿','核对关系与来源','待审候选']:['需求与依据','可选草稿','独立验证','待审候选']).map(title=>({title}))}/>
    <p className="muted">{run.mode==='ontology_only'?(run.state==='prepared'?'本体范围与来源已准备；请按来源证据继续人工建模和审核。':run.state==='generating'?'正在调用 Auto Ontology；本流程不生成指标SQL。':run.state==='ontology_generated'?'本体候选已生成：核对对象、属性、关系和来源后登记待审；尚未发布。':run.state==='candidate_registered'?'对象和属性已登记待审；没有生成或执行指标SQL。':'请查看过程记录与失败原因。'):run.state==='prepared'?(confirmedGmvAvailable?'人工依据已准备。可先核对依据，或直接查看已确认 GMV 查询模板。Auto Ontology 暂停接入，按已确认口径继续人工核对。':'人工依据已准备。请先核对对象、字段与缺口；当前按来源证据继续人工建模。'):run.state==='generating'?'正在生成草稿，完成后会显示结果。':run.state==='generated'?'草稿已生成：核对本体、SQL与证据后运行独立样例验证。':run.state==='validated'?(run.warehouse_validation&&!run.warehouse_validation.passed?'样例验证通过，但真实对账尚未通过；候选登记已阻断，请查看真实对账回执。':'样例验证已通过：可继续真实数仓只读对账；候选登记与正式发布分别处理。'):run.state==='candidate_registered'?'候选等待人工审核，尚未正式发布。':'请查看下方原因和过程记录。'}</p>
    <Space wrap style={{marginTop:24}}>
     {autoOntologyEnabled&&<Button loading={busy&&pendingAction==='generate'} disabled={!canWrite||!model?.configured||run.state!=='prepared'} onClick={()=>action('generate')}>{run.mode==='ontology_only'?'仅抽取本体候选':'可选：自动草拟方案与本体'}</Button>}
     {run.state==='prepared'&&run.mode==='metric_development'&&confirmedGmvAvailable&&onQuery&&<Button type="primary" disabled={busy} onClick={()=>onQuery('ec_gmv')}>查看已确认 GMV 查询模板</Button>}
     <Button loading={busy&&pendingAction==='validate'} disabled={!canWrite||!['generated','validated','validation_failed'].includes(run.state)} onClick={()=>action('validate')}>运行独立样例验证</Button>
     <Button loading={busy&&pendingAction==='warehouse-validate'} disabled={!['admin','reviewer'].includes(role)||run.state!=='validated'||!!run.warehouse_validation} onClick={()=>action('warehouse-validate')}>真实数仓只读对账</Button>
     {run.warehouse_validation?.status==='failed'&&run.warehouse_validation.error_code==='connection_failed'&&<Button loading={busy&&pendingAction==='warehouse-retry'} disabled={busy||!['admin','reviewer'].includes(role)||run.state!=='validated'} onClick={()=>action('warehouse-retry')}>重试连接失败对账</Button>}
     {autoOntologyEnabled&&<Button type="primary" loading={busy&&pendingAction==='candidates'} disabled={!canWrite||!['validated','ontology_generated'].includes(run.state)||(run.warehouse_validation&&!run.warehouse_validation.passed)} onClick={()=>action('candidates')}>登记为待审候选</Button>}
    </Space><p className="muted">记录：{run.id} · 正式发布：未发布 · 数仓成功返回查询：{run.warehouse_queries} · 数仓查询尝试：{run.warehouse_validation?.query_attempts||0} · SPG 写入：{run.graph_writes}</p>
    {run.error&&<Alert type="error" title={run.error}/>}
    {run.blocking_reasons?.length>0&&<Alert type="warning" title="当前方案被阻断" description={run.blocking_reasons.join('；')}/>}
    {run.state==='candidate_registered'&&<Alert type="success" title="已进入候选审核" action={run.candidate_batch?.id&&<Button onClick={()=>onReview(run.candidate_batch.id)}>审核本批候选</Button>} description={run.mode==='ontology_only'?'可在本体知识图谱 → 候选与审核查看。结构和来源核对完成；业务含义仍待审核。':'可在本体知识图谱 → 候选与审核查看。样例测试通过不等于业务批准或正式发布。'}/>}
   </Card>
   <Tabs activeKey={tab} onChange={setTab} style={{marginTop:18}} items={[
    {key:'basis',label:'开发依据与缺口',children:<Card title="生成前核对业务含义、来源与缺失项">{run.assessment?<DevelopmentBasis value={run.assessment}/>:<p>历史记录没有适用性快照；再次生成时服务端会按当前范围重新检查。</p>}</Card>},
    {key:'plan',label:'需求与计划',children:<Card title="需求理解与执行过程"><p>{run.plan?.intent||(run.mode==='ontology_only'?'本次仅抽取对象与属性，未生成指标开发方案。':'证据已准备，可生成方案。')}</p>{run.plan?.steps&&<ol>{run.plan.steps.map((s:string,i:number)=><li key={i}>{s}</li>)}</ol>}<Table<Json> rowKey={(_,i)=>String(i)} dataSource={run.events} pagination={false} columns={[{title:'阶段',dataIndex:'stage'},{title:'过程记录',dataIndex:'message'}]}/></Card>},
    {key:'ontology',label:'本体候选',children:run.ontology?<>
     <CandidateOverview role={role} selectedId={ontologyEntity} onSelect={setOntologyEntity} options={run.ontology.semantic_layer.terms.map((term:Json)=>({
       id:term.id,name:term.name||term.id,source:'Auto Ontology',
       url:`/api/development/runs/${run.id}/ontology-overview?entity=${encodeURIComponent(term.id)}`,
     }))}/>
     {run.plan?.relations?.length>0&&<Card title="开发方案关系" style={{marginTop:16}}><ModelCanvas nodes={graph.nodes} edges={graph.edges} fixed={false} onSelect={setSelected} caption="点击对象、属性或关系查看规划依据。"/>{selected&&<pre className="fine-definition">{JSON.stringify(selected.detail||selected,null,2)}</pre>}</Card>}
    </>:<p>抽取完成后显示实体总览。</p>},
    {key:'sql',label:'SQL 草稿',children:<Card title="可审查的查询草稿"><p>{run.mode==='ontology_only'?'当前模式只抽取对象和属性；指标开发需要单独形成口径、SQL和测试。':'当前产物是只读日汇总查询；建表、调度发布与生产执行尚未开放。'}</p><pre className="fine-definition">{run.plan?.sql||(run.mode==='ontology_only'?'本体抽取流程不生成指标SQL。':'尚未生成')}</pre></Card>},
    {key:'warehouse',label:'真实数仓对账',children:<Card title="模型 SQL 与独立模板的同范围对账">{run.warehouse_validation?<><Alert type={run.warehouse_validation.passed?'success':'warning'} title={'真实对账：'+({passed:'通过',running:'运行中',different:'存在差异',no_data:'无数据，未验收',failed:'失败',outcome_unknown:'远端状态待核查'} as Json)[run.warehouse_validation.status]} description={run.warehouse_validation.error||run.warehouse_validation.note}/><p>业务日期：{run.request.start} 至 {run.request.end}；快照：{run.request.partition}。本地样例验证与真实查询分别留痕；空结果不当作正确性通过。</p><Table<Json> rowKey="business_date" pagination={false} dataSource={run.warehouse_validation.rows} columns={[{title:'业务日期',dataIndex:'business_date'},{title:'模型 SQL 实际值',dataIndex:'actual'},{title:'独立模板预期值',dataIndex:'expected'},{title:'逐日结果',render:(_,r)=>r.passed?'一致':'差异'}]}/><Table<Json> rowKey="business_date" pagination={false} dataSource={run.warehouse_validation.baseline_diagnostics||[]} columns={[{title:'来源业务日期',dataIndex:'business_date'},{title:'来源行数',dataIndex:'source_rows'},{title:'金额 NULL 行数',dataIndex:'null_values'}]}/><p className="muted">当前第 {run.warehouse_validation.attempt||1} 次对账；历史失败 {run.warehouse_validation_history?.length||0} 次。只重试连接失败，复用原 SQL 与本体，不调用模型。</p>{run.warehouse_validation_history?.length>0&&<details><summary>查看历史失败回执</summary><pre className="fine-definition">{JSON.stringify(run.warehouse_validation_history,null,2)}</pre></details>}<details><summary>查看两份实际 SQL 与版本回执</summary><pre className="fine-definition">{JSON.stringify(run.warehouse_validation,null,2)}</pre></details></>:<p>先运行独立样例验证，再由管理员或审核人点击“真实数仓只读对账”。本步骤执行两次受限 SELECT，不发布任务、不写数据、不向模型发送结果。</p>}</Card>},
    {key:'validation',label:'独立样例验证',children:<Card title="独立预期与实际执行结果">{run.validation?<><Alert type={run.validation.passed?'success':'error'} title={run.validation.passed?'独立样例验证通过':'独立样例验证未通过'} description={run.validation.note}/>{run.validation.sql_errors.map((s:string)=><p key={s}>{s}</p>)}<Space wrap style={{margin:'16px 0'}}>{run.validation.layers.map((l:Json)=><Tag key={l.name} color={l.passed?'green':'red'}>{l.name} · {l.passed?'通过':'未通过'}</Tag>)}</Space><Table<Json> rowKey="id" dataSource={run.validation.cases} pagination={false} scroll={{x:650}} columns={[{title:'测试场景',dataIndex:'label'},{title:'独立预期',render:(_,r)=><pre>{JSON.stringify(r.expected,null,2)}</pre>},{title:'实际结果',render:(_,r)=><pre>{r.error||JSON.stringify(r.actual,null,2)}</pre>},{title:'结果',render:(_,r)=><Tag color={r.passed?'green':'red'}>{r.passed?'通过':'失败'}</Tag>}]}/></>:<p>生成草稿后点击“运行独立样例验证”。预期来自已确认口径的独立样例，不向模型提供测试行或答案。</p>}</Card>},
    {key:'evidence',label:'证据与回执',children:<Card title="版本化来源与真实调用回执"><p>基线：{run.context.baseline_hash}</p>{run.context.evidence.map((e:Json)=><details key={e.id} style={{overflowWrap:'anywhere',marginBottom:12}}><summary>{e.id} · {e.locator}</summary><p>{e.path}</p><code>SHA-256：{e.sha256}</code></details>)}{run.receipts.map((r:Json,i:number)=><details key={i}><summary>模型回执 {i+1} · {r.origin} · {r.llm_calls} 次调用</summary><pre className="fine-definition">{JSON.stringify(r,null,2)}</pre></details>)}</Card>},
   ]}/>
  </>}
  <Card title="已有开发记录" style={{marginTop:18}}><Table<Json> rowKey="id" dataSource={runs} pagination={{pageSize:5}} columns={[{title:'需求',dataIndex:'requirement'},{title:'记录 ID',dataIndex:'id',render:(id:string)=><code>{id}</code>},{title:'状态',dataIndex:'state',render:s=>names[s]||s},{title:'操作',render:(_,r)=><Button disabled={busy} onClick={async()=>{setRun(await api('/runs/'+r.id));setTab('plan')}}>查看开发记录</Button>}]} scroll={{x:600}}/></Card>
 </div>
}
