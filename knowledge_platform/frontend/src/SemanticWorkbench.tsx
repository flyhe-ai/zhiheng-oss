import React,{useEffect,useMemo,useState} from 'react';
import {Alert,Button,Card,Checkbox,Descriptions,Drawer,Empty,Form,Input,Modal,Select,Space,Table,Tabs,Tag} from 'antd';
import {ModelCanvas} from './Ontology';
import {Trend} from './Ecommerce';
import {SemanticQuality} from './SemanticQuality';
import {SourceIngestion} from './SourceIngestion';
import {GovernedModelsPanel} from './GovernedModelsPanel';
import {MetricWorkspace,OperationsPanel,BusinessInstancesPanel} from './GovernanceExtensions';
import {governanceHash} from './MetricWorkbenchModel';
import {semanticInitialTab} from './semanticInitialTab.mjs';
type Json=Record<string,any>;
async function api(path:string,method='GET',body?:Json){
 const response=await fetch('/api/semantic/v1'+path,{method,headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});
 const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'参数不符合语义服务契约');return data;
}
const states:Json={draft:'草稿',approved:'已审核',projecting:'交换与投影中',projected:'回读通过，待激活',active:'当前发布',superseded:'历史版本',projection_failed:'投影未通过',outcome_unknown:'远端状态待核查'};
const maturity:Json={confirmed:'已确认',reference:'参考，待核实',needs_evidence:'缺少证据'};
const kinds:Json={entity:'业务对象',business:'跨系统业务身份',property:'属性',relation:'关系',metric:'指标',action:'动作定义',concept:'业务规则',rule:'规则',dimension:'维度'};
const statusNames:Json={answered:'已有依据',needs_query:'需要实际查询',needs_evidence:'需要补充证据',not_found:'没有找到依据',reuse:'可以复用',development_required:'需要建设数据链路',needs_confirmation:'需要确认口径',unsupported:'当前不支持'};

export function SemanticWorkbench({role,onWorkbench}:{role:string;onWorkbench:()=>void}){
 const [queryDraft,setQueryDraft]=useState<Json|null>(null);
 const [tab,setTab]=useState(()=>semanticInitialTab(location.hash)),[info,setInfo]=useState<Json|null>(null),[releases,setReleases]=useState<Json[]>([]),[release,setRelease]=useState<Json|null>(null);
 const [error,setError]=useState(''),[pending,setPending]=useState(''),[answer,setAnswer]=useState<Json|null>(null),[useModel,setUseModel]=useState(false);
 const [graph,setGraph]=useState<Json|null>(null),[selected,setSelected]=useState<Json|null>(null);
 const [tokens,setTokens]=useState<Json[]>([]),[secret,setSecret]=useState(''),[mcp,setMcp]=useState<Json|null>(null);
 const [plan,setPlan]=useState<Json|null>(null),[run,setRun]=useState<Json|null>(null),[queryForm]=Form.useForm();
 const [search,setSearch]=useState(''),[kind,setKind]=useState(''),[reason,setReason]=useState('核对已确认GMV与参考定义的证据、成熟度和使用范围');
 const canReview=['admin','reviewer'].includes(role);
 async function refresh(){const status=await api('/status');setInfo(status);setReleases((await api('/releases')).items);if(role==='admin')setTokens((await api('/access-tokens')).items)}
 useEffect(()=>{refresh().catch(e=>setError(e.message))},[]);
 async function perform(name:string,work:()=>Promise<void>){setPending(name);setError('');try{await work()}catch(e:any){setError(e.message)}finally{setPending('')}}
 async function selectRelease(id:string){setRelease(await api('/releases/'+id))}
 async function releaseAction(action:string){if(!release)return;await perform(action,async()=>{
  const body:Json={expected_hash:release.content_hash,reason};if(action==='activate')body.expected_generation=info?.generation||0;
  const result=await api('/releases/'+release.id+'/'+action,'POST',body);
  await refresh();await selectRelease(release.id);
  if(action==='activate'){setAnswer(null);setPlan(null);setRun(null);setGraph(null)}
  if(result.error)setError(result.error);
 })}
 async function loadGraph(page=1){await perform('graph',async()=>setGraph(await api('/graph?'+new URLSearchParams({search,kind,page:String(page),page_size:'15'}))))}
 const graphData=useMemo(()=>{
  const records:Json[]=[...(graph?.items||[]),...(graph?.neighbors||[])];const lookup=new Map(records.map(r=>[r.id,r]));
  const links=(graph?.relationships||[]).filter((r:Json)=>lookup.has(r.source)&&lookup.has(r.target));
  return {nodes:records.slice(0,55).map(r=>({id:r.id,label:r.name,kind:r.kind==='entity'?'type':r.kind,detail:r})),
   edges:links.map((r:Json)=>({id:r.id,source:r.source,target:r.target,label:r.name,detail:r}))};
 },[graph]);
 function evidence(refs:Json[]){return refs?.map((r:Json,i:number)=><details key={i}><summary>{r.id||'证据 '+(i+1)} · {r.locator||'来源修订'}</summary><p>{r.path||r.source_name||r.source_id}</p><code>{r.sha256||r.block_sha256}</code>{(r.quote||r.excerpt)&&<pre className="fine-definition">{r.quote||r.excerpt}</pre>}</details>)}
 return <div className="onto-workspace semantic-workspace">
  <div className="page-heading"><div><h1>更多管理</h1><p>查看全部来源、已发布本体和语义版本。</p></div><Space wrap><Button onClick={onWorkbench}>返回指标工作台</Button><Button disabled={!!pending} onClick={()=>perform('refresh',refresh)}>刷新语义状态</Button></Space></div>
  {error&&<Alert type="error" title={error} style={{marginBottom:16}}/>}
  <Card size="small"><Space wrap><Tag color={info?.active_release?'green':'gold'}>{info?.active_release?'已有当前语义发布':'尚未激活语义发布'}</Tag><span>激活代数 {info?.generation||0}</span>{info?.active_release&&<code>{info.active_release}</code>}<Tag>本机服务</Tag><Tag>类型模型；业务实例独立探查</Tag></Space></Card>
  {!info?.active_release&&<Alert style={{marginTop:16}} type="info" title="先准备并发布语义版本" description="审核发布清单、完成Ossie交换与SPG隔离投影回读，再激活供问答和查数使用。参考定义保持参考状态。" action={<Button onClick={()=>setTab('releases')}>进入版本发布</Button>}/>}
  <div className="semantic-quick-nav"><span className="semantic-quick-label">常用路径</span><Space wrap>
    {canReview&&<Button href={governanceHash()}>指标治理</Button>}
    <Button type={tab==='graph'?'primary':'default'} onClick={()=>{setTab('graph');if(!graph)void loadGraph()}}>已发布本体</Button>
    <Select aria-label="管理入口" placeholder="更多管理" style={{minWidth:150}} value={['sources','governance','instances','operations','quality','releases','integration'].includes(tab)?tab:undefined}
      onChange={setTab} options={[
        {value:'sources',label:'来源采集'},
        {value:'governance',label:'本体修订与审核'},
        ...(canReview?[{value:'instances',label:'业务实例'},{value:'operations',label:'运行与恢复'},{value:'quality',label:'质量与来源'}]:[]),
        {value:'releases',label:'版本发布与回滚'},
        {value:'integration',label:'只读 API 与 MCP'},
      ]}/>
  </Space><span className="semantic-quick-note">常用工作只保留一层入口，来源、审核、版本和集成放在“更多管理”。</span></div>
  <Tabs tabBarStyle={{display:'none'}} activeKey={tab} onChange={setTab} items={[
   {key:'sources',label:'来源采集',children:<SourceIngestion role={role}/>},
   {key:'governance',label:'本体修订与审核',children:<GovernedModelsPanel role={role}/>},
   {key:'metrics',label:'指标查询',children:<MetricWorkspace role={role} initialRequest={queryDraft}/>},
   ...(canReview?[{key:'instances',label:'业务实例',children:<BusinessInstancesPanel role={role}/>}]:[]),
   ...(canReview?[{key:'operations',label:'运行与恢复',children:<OperationsPanel/>}]:[]),
   ...(canReview?[{key:'quality',label:'质量与来源',children:<SemanticQuality/>}]:[]),
   {key:'ask',label:'问答与查数',children:<>
    <Card title="先解释业务，再确认数据范围"><Form layout="vertical" initialValues={{question:'GMV怎么计算？采用哪些字段与过滤规则？'}} onFinish={v=>perform('ask',async()=>setAnswer(await api('/ask','POST',{...v,previous_id:answer?.id||null,use_model:useModel,idempotency_key:crypto.randomUUID()})))}>
     <Form.Item name="question" label="你的问题" rules={[{required:true,min:2}]}><Input.TextArea rows={3} maxLength={3000}/></Form.Item>
     <Space wrap><Checkbox checked={useModel} onChange={e=>setUseModel(e.target.checked)}>使用已配置模型选择相关事实</Checkbox><Button type="primary" htmlType="submit" loading={pending==='ask'} disabled={!!pending||!info?.active_release}>回答并展示证据</Button>{answer&&<Button disabled={!!pending} onClick={()=>setAnswer(null)}>开始新话题</Button>}</Space>
     <p className="muted">模型只选择有依据的事实；本按钮不执行数据查询。参考定义与缺口会明确标记。</p>
    </Form>{answer&&<><Alert type={answer.status==='answered'?'success':'warning'} title={statusNames[answer.status]||answer.status}/><pre className="fine-definition" style={{whiteSpace:'pre-wrap'}}>{answer.answer}</pre><p>语义发布：<code>{answer.release_id}</code> · 本次数据查询：未执行</p>{answer.query_suggestion&&<Alert type={answer.query_suggestion.status==='ready'?'success':'info'} title={answer.query_suggestion.status==='ready'?'日期与指标已明确，可进入查询预览':'请继续补充日期、快照或业务依据'} description={<><p>{answer.query_suggestion.notice}</p>{answer.query_suggestion.missing.length>0&&<p>待补充：{answer.query_suggestion.missing.join('、')}</p>}{answer.query_suggestion.blocked_metric_ids.length>0&&<p>缺少可执行口径：{answer.query_suggestion.blocked_metric_ids.join('、')}</p>}</>} action={answer.query_suggestion.status==='ready'&&<Button onClick={()=>{setQueryDraft(answer.query_suggestion.request);setTab('metrics')}}>进入指标查询预览</Button>}/>}<p className="muted">继续提交会沿用本轮上下文；切换主题请点击“开始新话题”。</p>{evidence(answer.citations)}{answer.model_receipt&&<details><summary>模型调用回执与用量</summary><pre className="fine-definition">{JSON.stringify(answer.model_receipt,null,2)}</pre></details>}</>}</Card>
    <Card title="已确认指标的真实只读查询" style={{marginTop:18}}><Form form={queryForm} layout="vertical" onValuesChange={()=>{setPlan(null);setRun(null)}} initialValues={{metric_id:'ec_gmv',start:'2026-11-10',end:'2026-11-10',partition:'2026-11-11'}} onFinish={v=>perform('preview',async()=>{setRun(null);setPlan(await api('/query/preview','POST',{...v,release_id:info?.active_release}))})}>
     <Form.Item name="metric_id" label="指标"><Select options={[{value:'ec_gmv',label:'电商GMV'},{value:'ec_refund_amount',label:'退款金额（成功时间待核实）'},{value:'ec_valid_order_cnt',label:'有效订单量（来源迁移待核实）'}]}/></Form.Item>
     <div style={{display:'flex',gap:16,flexWrap:'wrap'}}>{[['start','业务开始日期'],['end','业务结束日期'],['partition','单一快照分区']].map(([k,label])=><Form.Item key={k} name={k} label={label} rules={[{required:true}]}><Input type="date"/></Form.Item>)}</div>
     <Space wrap><Button htmlType="submit" disabled={!!pending||!info?.active_release} loading={pending==='preview'}>预览版本化SQL</Button><Button type="primary" loading={pending==='query'} disabled={!canReview||!!pending||!plan?.can_trial} onClick={()=>perform('query',async()=>{
      const queued=await api('/query','POST',{...queryForm.getFieldsValue(),release_id:plan!.semantic_binding.release_id,expected_plan_hash:plan!.plan_hash});setRun(queued);
      for(let i=0;i<100;i++){const value=await api('/runs/'+queued.id);setRun(value);if(!['queued','running','cancel_requested'].includes(value.state))return;await new Promise(r=>setTimeout(r,800))}
      throw new Error('仍在执行，可稍后查看运行回执。');
     })}>执行授权只读查询</Button></Space></Form>
     {plan&&<><Alert style={{marginTop:16}} type={plan.can_trial?'info':'warning'} title={plan.can_trial?'计划就绪，请核对后执行':'当前指标不能执行'} description={plan.limitations.join(' ')}/>{plan.sql&&<pre className="fine-definition">{plan.sql}</pre>}<p>语义版本：{plan.semantic_binding.release_id}</p></>}
     {run&&<><p>运行状态：<Tag>{run.state}</Tag> · {run.id}</p>{run.error&&<Alert type="error" title={run.error}/>} {run.result&&<><Trend rows={run.result.rows} unit={run.result.unit}/><Table<Json> rowKey="business_date" dataSource={run.result.rows} pagination={false} columns={[{title:'业务日期',dataIndex:'business_date'},{title:'实际值',dataIndex:'value',render:v=>v===null?'NULL':v},{title:'来源行数',dataIndex:'source_rows'},{title:'NULL行数',dataIndex:'null_values'}]}/><details><summary>查看完整执行回执</summary><pre className="fine-definition">{JSON.stringify(run,null,2)}</pre></details></>}</>}
    </Card></>},
   {key:'graph',label:'已发布本体',children:<Card title="业务对象、属性、关系与动作定义"><Space wrap><Input value={search} onChange={e=>setSearch(e.target.value)} placeholder="搜索名称或语义ID" aria-label="搜索已发布本体"/><Select style={{width:150}} value={kind} onChange={setKind} options={[{value:'',label:'全部类型'},...Object.entries(kinds).map(([value,label])=>({value,label}))]}/><Button disabled={!!pending||!info?.active_release} loading={pending==='graph'} onClick={()=>loadGraph()}>读取并核验SPG</Button></Space>
    {graph?<><p className="muted">当前发布 {graph.release_id} · SPG 项目 {graph.project_id} · 本次完整回读已核对。显示当前页与已载入邻居；参考关系不能直接作为已验证JOIN。</p><ModelCanvas nodes={graphData.nodes} edges={graphData.edges} fixed={false} onSelect={n=>setSelected(n.detail||n)} caption="点击对象或关系查看业务含义、映射、成熟度与证据。"/><Table<Json> rowKey="id" dataSource={graph.items} onRow={r=>({onClick:()=>setSelected(r),tabIndex:0,onKeyDown:e=>{if(e.key==='Enter')setSelected(r)}})} pagination={{current:graph.page,pageSize:graph.page_size,total:graph.total,onChange:p=>loadGraph(p)}} columns={[{title:'名称',dataIndex:'name'},{title:'类型',dataIndex:'kind',render:v=>kinds[v]||v},{title:'成熟度',dataIndex:'maturity',render:v=><Tag color={v==='confirmed'?'green':'gold'}>{maturity[v]||v}</Tag>}]} /></>:<Empty description="读取当前发布的图谱投影，查看业务语义及依据"/>}</Card>},
   {key:'releases',label:'版本发布与回滚',children:<>
    <Card title="准备与核对发布清单"><p>只有GMV等已有确认依据保留已确认状态；其他对象、关系和动作仍为参考。发布不执行资金动作、DDL或调度。</p><Input.TextArea value={reason} onChange={e=>setReason(e.target.value)} rows={2} maxLength={1000} aria-label="发布审核说明"/><Button style={{marginTop:12}} type="primary" disabled={!canReview||!!pending||reason.length<5} loading={pending==='prepare'} onClick={()=>perform('prepare',async()=>{const r=await api('/releases','POST',{reason});await refresh();await selectRelease(r.id)})}>准备当前来源的发布包</Button>
     <Table<Json> style={{marginTop:16}} rowKey="id" dataSource={releases} pagination={{pageSize:5}} columns={[{title:'版本',dataIndex:'id',render:v=><code>{v}</code>},{title:'状态',dataIndex:'state',render:v=>states[v]||v},{title:'操作',render:(_,r)=><Button disabled={!!pending} onClick={()=>perform('detail',()=>selectRelease(r.id))}>查看发布清单</Button>}]}/>
    </Card>
    {release&&<Card style={{marginTop:18}} title={<Space><span>选定发布清单</span><Tag>{states[release.state]}</Tag></Space>}><Descriptions column={1} items={[{key:'id',label:'版本',children:release.id},{key:'h',label:'内容摘要',children:<code style={{overflowWrap:'anywhere'}}>{release.content_hash}</code>},{key:'count',label:'可访问语义记录',children:release.record_count}]}/>
     <Space wrap><Button disabled={!canReview||!!pending||!['draft','approved'].includes(release.state)} loading={pending==='approve'} onClick={()=>releaseAction('approve')}>审核发布清单</Button><Button disabled={!canReview||!!pending||!['approved','projection_failed','outcome_unknown','projected'].includes(release.state)} loading={pending==='project'} onClick={()=>releaseAction('project')}>交换并投影到隔离图谱</Button><Button type="primary" disabled={!canReview||!!pending||!['projected','superseded'].includes(release.state)} loading={pending==='activate'} onClick={()=>releaseAction('activate')}>{release.state==='superseded'?'核验并回滚到此版本':'核验并激活版本'}</Button>{release.projection&&<Button href={'/api/semantic/v1/releases/'+release.id+'/exchange'}>下载Ossie交换包</Button>}</Space>
     {pending==='project'&&<Alert style={{marginTop:12}} type="info" title="正在执行官方转换、隔离投影及完整回读" description="未通过之前不会激活；源项目1–5保持独立。"/>}
     {release.error&&<Alert type="error" style={{marginTop:12}} title={release.error}/>}
     {release.projection&&<><p>SPG 项目 {release.projection.project_id} · 节点 {release.projection.node_count} · 依赖 {release.projection.edge_count} · 回读 {release.projection.verified?'通过':'未通过'}</p><details><summary>查看Ossie损失报告与投影回执</summary><pre className="fine-definition">{JSON.stringify(release.projection,null,2)}</pre></details></>}
     <Table<Json> style={{marginTop:16}} size="small" rowKey="id" dataSource={release.records} pagination={{pageSize:8}} columns={[{title:'语义定义',dataIndex:'name'},{title:'类型',dataIndex:'kind',render:v=>kinds[v]||v},{title:'成熟度',dataIndex:'maturity',render:v=>maturity[v]||v},{title:'查询',render:(_,r)=>r.queryable?'已确认模板':'不可直接执行'}]} onRow={r=>({onClick:()=>setSelected(r)})}/>
    </Card>}</>},
   {key:'integration',label:'只读API与MCP',children:<Card title="供本机应用与Agent共用语义"><p>服务地址 <code>http://127.0.0.1:8527/api/semantic/v1</code>；MCP 地址 <code>http://127.0.0.1:8527/mcp</code>。目前限定本机，令牌不能查询数仓、调用模型、审核或发布。</p><pre className="fine-definition">{'Authorization: Bearer <你的只读令牌>\nPOST /api/semantic/v1/retrieve\n{"question":"GMV如何计算"}\n\nMCP 2025-03-26 · JSON Streamable HTTP\n工具：semantic_status / retrieve / ask / get_release'}</pre>
    <Button disabled={!!pending} loading={pending==='mcp'} onClick={()=>perform('mcp',async()=>{
     async function rpc(id:number,method:string,params?:Json){const response=await fetch('/mcp',{method:'POST',headers:{'Content-Type':'application/json','Accept':'application/json, text/event-stream'},body:JSON.stringify({jsonrpc:'2.0',id,method,params})});const v=await response.json();if(!response.ok||v.error)throw new Error(v.error?.message||'MCP连接未通过');return v.result}
     const initialize=await rpc(1,'initialize',{protocolVersion:'2025-03-26',clientInfo:{name:'zhiheng-browser-check',version:'1'},capabilities:{}});const tools=await rpc(2,'tools/list');const result=await rpc(3,'tools/call',{name:'semantic_status',arguments:{}});setMcp({initialize,tools,result});
    })}>验证MCP初始化与只读工具</Button>{mcp&&<><Alert style={{marginTop:12}} type="success" title="MCP初始化、工具列表和状态读取通过"/><details><summary>查看协议回执</summary><pre className="fine-definition">{JSON.stringify(mcp,null,2)}</pre></details></>}
    {role==='admin'&&<><h3>集成访问令牌</h3><p>只存哈希、最长30天；明文仅签发时显示一次，撤销立即生效。</p><Form layout="inline" initialValues={{name:'本机只读客户端',days:30}} onFinish={v=>perform('token',async()=>{const r=await api('/access-tokens','POST',{name:v.name,days:Number(v.days)});setSecret(r.token);await refresh()})}><Form.Item name="name" rules={[{required:true,min:2}]}><Input placeholder="客户端名称" aria-label="客户端名称"/></Form.Item><Form.Item name="days" rules={[{required:true}]}><Input type="number" min={1} max={30} aria-label="令牌有效天数"/></Form.Item><Button htmlType="submit" disabled={!!pending} loading={pending==='token'}>签发只读令牌</Button></Form><Table<Json> rowKey="id" dataSource={tokens} pagination={false} style={{marginTop:12}} columns={[{title:'客户端',dataIndex:'name'},{title:'到期',dataIndex:'expires',render:v=>new Date(v*1000).toLocaleString()},{title:'状态',dataIndex:'revoked',render:v=>v?'已撤销':'有效期内'},{title:'操作',render:(_,r)=><Button danger disabled={!!pending||!!r.revoked} onClick={()=>perform('revoke',async()=>{await api('/access-tokens/'+r.id,'DELETE');await refresh()})}>撤销访问</Button>}]}/></>}
   </Card>},
  ]}/>
  <Drawer title={selected?.name||'语义详情'} open={!!selected} onClose={()=>setSelected(null)} width={620}>{selected&&<><Space><Tag>{kinds[selected.kind]||selected.kind}</Tag><Tag>{maturity[selected.maturity]||selected.maturity}</Tag><Tag>{selected.queryable?'受控模板可查询':'参考或待核实'}</Tag></Space><pre className="fine-definition" style={{whiteSpace:'pre-wrap'}}>{typeof selected.definition==='string'?selected.definition:JSON.stringify(selected.definition,null,2)}</pre>{selected.mapping&&<><h3>物理映射</h3><pre className="fine-definition">{JSON.stringify(selected.mapping,null,2)}</pre></>}<h3>来源证据</h3>{evidence(selected.evidence)}{selected.executable===false&&<p>动作是声明，本次没有执行业务操作。</p>}</>}</Drawer>
  <Modal title="只读令牌仅显示一次" open={!!secret} onCancel={()=>setSecret('')} onOk={()=>setSecret('')}><p>请由你保存到客户端凭据配置；关闭后无法再次读取明文。</p><Input.Password value={secret} readOnly autoComplete="off"/></Modal>
 </div>
}
