import React,{useEffect,useState} from 'react';
import {Alert,Button,Card,Checkbox,Collapse,Descriptions,Space,Table,Tag} from 'antd';

type Json=Record<string,any>;
async function qualityApi(path:string,method='GET',body?:Json){
 const response=await fetch('/api/semantic/v1'+path,{method,headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});
 const data=await response.json();if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'质量接口请求失败');return data;
}

export function SemanticQuality(){
 const [suite,setSuite]=useState<Json|null>(null),[run,setRun]=useState<Json|null>(null),[sources,setSources]=useState<Json|null>(null),[metrics,setMetrics]=useState<Json|null>(null),[warehouse,setWarehouse]=useState<Json|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(''),[useModel,setUseModel]=useState(false);
 async function load(){setError('');const outcomes=await Promise.allSettled([
  qualityApi('/quality/suite').then(setSuite),qualityApi('/evidence/metrics').then(setMetrics),
  qualityApi('/sources/checks').then(async h=>{if(h.items?.[0])setSources(await qualityApi('/sources/checks/'+h.items[0].id))}),
  qualityApi('/quality/runs').then(async h=>{if(h.items?.[0])setRun(await qualityApi('/quality/runs/'+h.items[0].id))}),
  qualityApi('/evidence/warehouse-checks').then(async h=>{if(h.items?.[0])setWarehouse(await qualityApi('/evidence/warehouse-checks/'+h.items[0].id))})
 ]);const failure=outcomes.find(o=>o.status==='rejected');if(failure?.status==='rejected')setError(failure.reason.message)}
 useEffect(()=>{load()},[]);
 async function perform(name:string,fn:()=>Promise<void>){setBusy(name);setError('');try{await fn()}catch(e:any){setError(e.message)}finally{setBusy('')}}
 async function runGold(){if(!suite)return;await perform('gold',async()=>setRun(await qualityApi('/quality/runs','POST',{idempotency_key:crypto.randomUUID(),expected_suite_hash:suite.sha256,use_model:useModel})))}
 return <Card className="semantic-quality" title="语义质量与来源核查">
  {error&&<Alert type="error" title={error} style={{marginBottom:12}}/>}
  <p>固定黄金集用于检查召回、证据、拒答、口径变更和缺表分流；规则评测与真实模型评测分开记录，不会执行数仓查询或修改发布版本。</p>
  <Space wrap><Button disabled={!!busy} onClick={()=>perform('refresh',load)} loading={busy==='refresh'}>刷新质量基线</Button><Checkbox disabled={!!busy} checked={useModel} onChange={e=>setUseModel(e.target.checked)}>真实模型评测（按黄金集约9次调用）</Checkbox><Button type="primary" disabled={!suite||!!busy} loading={busy==='gold'} onClick={runGold}>运行固定黄金集</Button><Button disabled={!!busy} loading={busy==='source'} onClick={()=>perform('source',async()=>setSources(await qualityApi('/sources/checks','POST')))}>检查来源变化</Button><Button disabled={!!busy} loading={busy==='warehouse'} onClick={()=>perform('warehouse',async()=>setWarehouse(await qualityApi('/evidence/warehouse-checks','POST',{idempotency_key:crypto.randomUUID()})))}>只读核查数仓字段</Button></Space>
  {suite&&<Descriptions style={{marginTop:14}} size="small" column={2} items={[{key:'count',label:'黄金问题数',children:suite.case_count},{key:'threshold',label:'通过阈值',children:(suite.threshold*100)+'%'},{key:'hash',label:'黄金集摘要',children:<code>{suite.sha256}</code>},{key:'scope',label:'范围',children:suite.scope}]}/>} 
  {run&&<><p>当前报告：{run.mode==='real_model_fact_selection'?'真实模型事实选择':'规则服务'}{run.model?' · '+run.model:''} · {run.id}</p><Alert style={{marginTop:14}} type={run.summary?.accepted?'success':'warning'} title={run.summary?.accepted?'黄金集通过':'黄金集未达到退出条件'} description={`通过 ${run.summary?.passed}/${run.summary?.total}；关键用例 ${run.summary?.critical_passed}/${run.summary?.critical_total}；数据查询 ${run.warehouse_queries} 次；模型调用 ${run.model_calls} 次。`}/><Table<Json> style={{marginTop:12}} size="small" rowKey="id" dataSource={run.cases} pagination={{pageSize:8}} columns={[{title:'用例',dataIndex:'id'},{title:'操作',dataIndex:'operation'},{title:'结果',render:(_,r)=><Tag color={r.passed?'green':'red'}>{r.passed?'通过':'失败'}</Tag>},{title:'失败检查',render:(_,r)=>r.checks.filter((c:Json)=>!c.passed).map((c:Json)=>c.name).join('、')||'—'}]} expandable={{expandedRowRender:(r:Json)=><pre className="fine-definition">{JSON.stringify(r,null,2)}</pre>}}/></>}
  {metrics&&<><h3 style={{marginTop:20}}>首批指标证据</h3><Table<Json> size="small" rowKey="id" dataSource={metrics.items} pagination={false} columns={[{title:'指标',dataIndex:'name'},{title:'成熟度',dataIndex:'maturity',render:v=>v==='confirmed'?'已确认':'待补证据'},{title:'查询',render:(_,r)=><Tag>{r.queryable?'可执行模板':'待补证据'}</Tag>},{title:'证据数',render:(_,r)=>r.evidence?.length||0},{title:'限制',render:(_,r)=>(r.limitations||[]).join('；')}]} expandable={{expandedRowRender:(r:Json)=><><p>{r.definition}</p>{[...r.evidence,...r.sql_excerpts].map((e:Json,i:number)=><div key={i} style={{marginBottom:12}}><p>{e.path} · {e.locator}</p><code>{e.sha256}</code>{e.quote&&<pre className="fine-definition">{e.quote}</pre>}</div>)}</>}}/></>}
  {sources&&<><h3 style={{marginTop:20}}>来源检查</h3><Alert type={sources.state==='unchanged'?'success':'warning'} title={sources.state==='unchanged'?'来源摘要一致':'来源发生变化或不可读'} description={`受影响记录 ${sources.affected_records?.length||0} 条；检查结果只产生影响清单，不自动激活。`}/><Collapse style={{marginTop:10}} items={[{key:'source-detail',label:'查看来源摘要与影响记录',children:<pre className="fine-definition">{JSON.stringify(sources,null,2)}</pre>}]}/></>}
  {warehouse&&<><h3 style={{marginTop:20}}>数仓元数据核查</h3><Alert type={warehouse.state==='succeeded'?'success':'warning'} title={warehouse.state==='succeeded'?'固定表 DESCRIBE 完成':'部分元数据核查失败'} description={`只读查询 ${warehouse.queries} 次；未读取业务明细。`}/><Collapse style={{marginTop:10}} items={[{key:'warehouse-detail',label:'查看字段回执',children:<pre className="fine-definition">{JSON.stringify(warehouse,null,2)}</pre>}]}/></>}
 </Card>
}
