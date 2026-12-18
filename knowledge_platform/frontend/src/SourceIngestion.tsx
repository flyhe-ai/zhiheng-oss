import React,{useEffect,useState} from 'react';
import {Alert,Button,Card,Checkbox,Descriptions,Form,Input,InputNumber,Modal,Select,Space,Table,Tag} from 'antd';
type Json=Record<string,any>;
async function api(path:string,method='GET',body?:Json){const r=await fetch('/api/ingestion'+path,{method,headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined});const v=await r.json();if(!r.ok)throw new Error(typeof v.detail==='string'?v.detail:'采集请求不符合契约');return v}
const providers:Json={file:'单个文件',directory:'本地目录',git:'Git已提交内容',warehouse:'数仓元数据',metabase:'Metabase定义'};
const states:Json={queued:'排队中',running:'采集中',succeeded:'采集完成',failed:'采集失败',interrupted:'运行中断，需检查',cancelled:'已取消',missing_review:'来源未返回，待核实',current:'当前可用'};
const fmt=(v:number)=>v?new Date(v*1000).toLocaleString():'—';
export function SourceIngestion({role}:{role:string}){
 const [sources,setSources]=useState<Json[]>([]),[runs,setRuns]=useState<Json[]>([]),[objects,setObjects]=useState<Json[]>([]),[selected,setSelected]=useState<Json|null>(null),[detail,setDetail]=useState<Json|null>(null),[run,setRun]=useState<Json|null>(null),[versions,setVersions]=useState<Json[]>([]),[open,setOpen]=useState(false),[error,setError]=useState(''),[busy,setBusy]=useState(''),[form]=Form.useForm();
 const provider=Form.useWatch('provider',form)||'directory';const admin=role==='admin';
 async function refresh(){const [s,r]=await Promise.all([api('/sources'),api('/runs')]);setSources(s.items);setRuns(r.items)}
 useEffect(()=>{refresh().catch(e=>setError(e.message))},[]);
 async function work(name:string,fn:()=>Promise<void>){setBusy(name);setError('');try{await fn()}catch(e:any){setError(e.message)}finally{setBusy('')}}
 async function selectSource(s:Json){setSelected(s);const [o,v]=await Promise.all([api('/sources/'+s.id+'/objects'),api('/sources/'+s.id+'/versions')]);setObjects(o.items);setVersions(v.items)}
 async function scan(s:Json){await work('scan',async()=>{let value=await api('/sources/'+s.id+'/scan','POST',{idempotency_key:crypto.randomUUID()});setRun(value);for(let i=0;i<120;i++){value=await api('/runs/'+value.id);setRun(value);if(!['queued','running'].includes(value.state))break;await new Promise(r=>setTimeout(r,1000))}await refresh();await selectSource(s)})}
 return <div>
  <Card title="来源持续采集" extra={admin&&<Button onClick={()=>{form.resetFields();setOpen(true)}}>配置采集来源</Button>}>
   <p>采集SQL、文档、数仓结构和Metabase定义，保存不可变版本与差异。周期由本机服务触发；停止或睡眠后恢复时补一次，不堆积重复任务。</p>
   {error&&<Alert type="error" title={error} style={{marginBottom:12}}/>}
   <Button disabled={!!busy} onClick={()=>work('refresh',refresh)}>刷新采集状态</Button>
   <Table<Json> style={{marginTop:14}} rowKey="id" dataSource={sources} pagination={{pageSize:5}} scroll={{x:850}} columns={[
    {title:'来源',dataIndex:'name'},{title:'类型',dataIndex:'provider',render:v=>providers[v]||v},{title:'状态',render:(_,s)=><Tag color={s.enabled?'green':'default'}>{s.enabled?'启用':'已暂停'}</Tag>},
    {title:'周期',render:(_,s)=>s.schedule_enabled?s.interval_seconds+' 秒':'手动'},{title:'下次触发',dataIndex:'next_due',render:fmt},
    {title:'凭据',render:(_,s)=>s.provider==='metabase'?(s.credential_configured?'已配置，不回显':'待配置'):'无需Key'},
    {title:'操作',render:(_,s)=><Space><Button disabled={!!busy} onClick={()=>work('objects',()=>selectSource(s))}>查看版本与差异</Button>{admin&&<><Button disabled={!!busy||!s.enabled} loading={busy==='scan'} onClick={()=>scan(s)}>立即采集</Button><Button disabled={!!busy} onClick={()=>work('policy',async()=>{await api('/sources/'+s.id,'PATCH',{enabled:!s.enabled,groups:s.groups,schedule_enabled:s.schedule_enabled,interval_seconds:s.interval_seconds});await refresh()})}>{s.enabled?'暂停':'恢复'}</Button></>}</Space>}
   ]}/>
   {run&&<Alert style={{marginTop:14}} type={run.state==='succeeded'?'success':run.state==='failed'?'error':'info'} title={states[run.state]||run.state} description={run.error||((run.summary?`新增 ${run.summary.added}、修改 ${run.summary.changed}、待核实缺失 ${run.summary.missing}、未变 ${run.summary.unchanged}。`:'等待采集完成。')+' 运行 '+run.id)}/>}
  </Card>
  {selected&&<Card style={{marginTop:18}} title={selected.name+' · 来源版本'}><p>完整内容版本 {versions.length} 个；相同内容重复采集复用版本，运行回执单独保留。缺失与读取失败不会删除历史原件。</p><Table<Json> rowKey="id" dataSource={versions} size="small" pagination={{pageSize:5}} columns={[{title:'版本',dataIndex:'id'},{title:'内容摘要',dataIndex:'content_hash'},{title:'接收时间',dataIndex:'created',render:fmt}]}/><Table<Json> rowKey="id" dataSource={objects} pagination={{pageSize:8}} columns={[{title:'来源对象',dataIndex:'external_key'},{title:'可用性',dataIndex:'availability',render:v=><Tag>{states[v]||v}</Tag>},{title:'操作',render:(_,o)=><Button onClick={()=>work('detail',async()=>setDetail(await api('/objects/'+o.id)))}>查看原文与差异</Button>}]}/></Card>}
  <Card style={{marginTop:18}} title="采集运行与失败回执"><Table<Json> rowKey="id" dataSource={runs} pagination={{pageSize:8}} columns={[{title:'运行',dataIndex:'id'},{title:'状态',dataIndex:'state',render:v=>states[v]||v},{title:'创建时间',dataIndex:'created',render:fmt},{title:'结果',render:(_,r)=>r.error||(r.summary?JSON.stringify(r.summary):'等待执行')}]}/></Card>
  <Modal title="配置授权采集来源" open={open} onCancel={()=>setOpen(false)} footer={null} width={640}>
   <Form form={form} layout="vertical" initialValues={{provider:'directory',interval_seconds:3600,schedule_enabled:true,auto_extract:false,base_url:'https://metabase.example.invalid',card_ids:'',dashboard_ids:'',database_ids:'',dashboard_discovery:true,recent_days:90,include_archived:false}} onFinish={v=>work('create',async()=>{
    const ids=(x:string)=>String(x||'').split(/[\s,，]+/).filter(Boolean).map(Number);
    const config=provider==='metabase'?{base_url:v.base_url,card_ids:ids(v.card_ids),database_ids:ids(v.database_ids),dashboard_ids:ids(v.dashboard_ids),dashboard_discovery:!!v.dashboard_discovery,recent_days:Number(v.recent_days),include_archived:!!v.include_archived}:provider==='warehouse'?{tables:String(v.tables||'').split(/[\s,，]+/).filter(Boolean)}:{root:v.root};
    const body:Json={name:v.name,provider,config,interval_seconds:v.interval_seconds,schedule_enabled:v.schedule_enabled,auto_extract:v.auto_extract};if(v.credential)body.credential=v.credential;
    await api('/sources','POST',body);form.setFieldValue('credential','');setOpen(false);await refresh();
   })}>
    <Form.Item name="name" label="来源名称" rules={[{required:true}]}><Input/></Form.Item><Form.Item name="provider" label="采集类型"><Select options={Object.entries(providers).map(([value,label])=>({value,label}))}/></Form.Item>
    {['file','directory','git'].includes(provider)&&<Form.Item name="root" label="授权本机路径" rules={[{required:true}]}><Input placeholder="仅扫描指定文件、目录或Git已提交内容"/></Form.Item>}
    {provider==='warehouse'&&<Form.Item name="tables" label="授权表（每行一张）" rules={[{required:true}]}><Input.TextArea rows={4} placeholder={'dwd_ec.dwd_trade_df_order_sku_detail\ndws_ec.dws_trade_order_detail'}/></Form.Item>}
    {provider==='metabase'&&<><Form.Item name="base_url" label="Metabase入口" rules={[{required:true}]}><Input/></Form.Item><Form.Item name="credential" label="Metabase API Key（只保存，不回显）"><Input.Password autoComplete="off"/></Form.Item><Form.Item name="dashboard_discovery" valuePropName="checked"><Checkbox>自动发现全部看板及其卡片</Checkbox></Form.Item><Form.Item name="recent_days" label="最近使用窗口（天）"><InputNumber min={1} max={3650}/></Form.Item><Form.Item name="include_archived" valuePropName="checked"><Checkbox>包含已归档看板</Checkbox></Form.Item><Form.Item name="card_ids" label="卡片ID，逗号分隔（关闭自动发现时使用）"><Input/></Form.Item><Form.Item name="dashboard_ids" label="看板ID，可选"><Input/></Form.Item><Form.Item name="database_ids" label="元数据数据库ID，可选"><Input/></Form.Item><p>仅读取定义和使用证据；不会执行卡片查询或发布报表。凭据优先保存在本机钥匙串。</p></>}
    <Form.Item name="interval_seconds" label="采集周期（秒）"><InputNumber min={60} max={604800}/></Form.Item><Form.Item name="schedule_enabled" valuePropName="checked"><Checkbox>启用本机周期采集</Checkbox></Form.Item><Form.Item name="auto_extract" valuePropName="checked"><Checkbox>将新修订自动排入文档本体提取（使用已配置模型）</Checkbox></Form.Item><Button type="primary" htmlType="submit" loading={busy==='create'}>保存采集配置</Button>
   </Form>
  </Modal>
  <Modal title="不可变原文与版本差异" open={!!detail} onCancel={()=>setDetail(null)} footer={null} width={850}>{detail&&<><Descriptions column={1} items={[{key:'key',label:'来源对象',children:detail.external_key},{key:'available',label:'可用性',children:states[detail.availability]||detail.availability}]}/><h3>与上一内容版本的差异</h3><pre className="fine-definition">{detail.diff||'没有文字差异；二进制或超限原件保留在来源归档。'}</pre>{detail.versions.map((v:Json)=><details key={v.revision_id}><summary>{v.revision_id} · {v.content_hash||states[v.availability]}</summary><pre className="fine-definition">{v.content||'该修订没有可展示的文本，历史原件保留。'}</pre></details>)}</>}</Modal>
 </div>
}
