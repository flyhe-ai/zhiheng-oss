import {useEffect,useState} from 'react';
import {Alert,Button,Descriptions,Drawer,Input,Popconfirm,Space,Tag} from 'antd';
import {releaseApi as api} from './SemanticReleaseFlow';
import {checkEntityRelease,type EntityOperation} from './entityReleasePreview';

type Json = Record<string, any>;
type ReleaseState={active_release:string|null;generation:number;pinned_revision:string|null;is_current_head:boolean};
const operationNames={online:'上线',offline:'下线',update:'更新'};
type Plan = {target:Json; generation:number; operation:EntityOperation; others:number};

export function EntityReleaseFlow({revision,onClose,onCatalog,onActivated}:{
  revision:Json; onClose:()=>void; onCatalog?:()=>void; onActivated:()=>void;
}) {
  const [live,setLive]=useState<ReleaseState|null>(null);
  const [plan,setPlan]=useState<Plan|null>(null);
  const [reason,setReason]=useState('按已审核修订切换'+revision.name+'的上线状态');
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[done,setDone]=useState(false);
  async function readLive():Promise<ReleaseState>{return api('/ontology/revisions/'+encodeURIComponent(revision.id)+'/release-state')}
  useEffect(()=>{
    let active=true;
    readLive().then(value=>{if(active)setLive(value)}).catch(e=>{if(active)setError(e.message)});
    return ()=>{active=false};
  },[revision.id]);
  async function work(label:string,fn:()=>Promise<void>){
    setBusy(label);setError('');
    try{await fn()}catch(e){setError(e instanceof Error?e.message:String(e))}finally{setBusy('')}
  }
  const pinned=live?.pinned_revision;
  const operation:EntityOperation=pinned===revision.id?'offline':pinned?'update':'online';
  const unsupported=!live?.active_release || (operation!=='offline' && !live.is_current_head);
  const label=operationNames[plan?.operation||operation];
  const currentLabel=!live?'读取中':pinned===revision.id?'当前版本收录此修订':pinned?'当前版本收录另一修订':'当前版本未收录';
  const state=plan?.target.state;
  async function prepare(){
    if(!live?.active_release)return;
    await work('prepare',async()=>{
      setPlan(null);
      const result=await api('/releases/prepare-item','POST',{revision_id:revision.id,operation,expected_generation:live.generation,reason});
      const [base,next,current]=await Promise.all([api('/releases/'+live.active_release),api('/releases/'+result.id),readLive()]);
      setLive(current);
      if(current.generation!==live.generation || current.active_release!==live.active_release)
        throw new Error('生效版本已切换，请重新准备。');
      let before=base;
      // The public release read can hide a superseded approval. The scoped backend
      // rebinds that precise record's evidence and confirms it is the sole omission.
      if(base.filtered_by_access && result.superseded_record && result.superseded_record.id===revision.semantic_id)
        before={...base,filtered_by_access:false,records:[...base.records,result.superseded_record]};
      const others=checkEntityRelease(before,next,revision,operation,pinned);
      setPlan({target:next,generation:live.generation,operation,others});
    });
  }
  async function advance(action:'approve'|'project'|'activate-item'){
    if(!plan)return;
    await work(action,async()=>{
      const body:Json={expected_hash:plan.target.content_hash,reason};
      if(action==='activate-item')Object.assign(body,{expected_generation:plan.generation,revision_id:revision.id,operation:plan.operation});
      const result=await api('/releases/'+plan.target.id+'/'+action,'POST',body);
      if(action==='activate-item'){
        setDone(true);onActivated();
        const current=await readLive();
        setLive(current);
        if(current.active_release!==plan.target.id || current.generation!==result.generation)
          throw new Error('激活已受理；当前生效版本已变化，请查看已治理本体。');
      }else{
        const target=await api('/releases/'+plan.target.id);
        setPlan({...plan,target});
        if(result.error)throw new Error(result.error);
      }
    });
  }
  const disabled=!!busy||reason.trim().length<5;
  return <Drawer title="单条治理发布" width="min(680px, 100vw)" open onClose={onClose} closable={!busy} maskClosable={!busy} keyboard={!busy}>
    <Descriptions size="small" column={1} items={[
      {key:'entity',label:'治理定义',children:revision.name},
      {key:'id',label:'语义标识',children:<code>{revision.semantic_id}</code>},
      {key:'revision',label:'已审核修订',children:<code>{revision.id}</code>},
      {key:'status',label:'当前状态',children:<Tag>{currentLabel}</Tag>},
      {key:'pinned',label:'当前版本收录修订',children:<code>{pinned||'—'}</code>},
      {key:'generation',label:'当前激活代数',children:live?.generation??'—'},
    ]}/>
    {error&&<Alert type="error" showIcon title={error}/>}
    {done?<Space direction="vertical" style={{marginTop:16}}>
      <Alert type={error?'warning':'success'} showIcon title={error?'请核对生效目录':`已完成${label}`}/>
      <Button type="primary" onClick={onCatalog||onClose}>{onCatalog?'查看生效定义':'返回修订'}</Button>
    </Space>:<>
      <p>以当前生效版本为底稿，仅加入、更新或移出所选治理定义。清单按原流程审核、投影并激活。</p>
      {live && unsupported && <Alert type="warning" showIcon title={live.active_release?'该修订已被替代且当前版本未收录。请选择当前已审核修订。':'需要先建立生效基线版本。'}/>}
      <Input.TextArea aria-label="单条发布原因" value={reason} onChange={e=>setReason(e.target.value)} maxLength={1000} rows={2}/>
      <Space wrap style={{marginBlock:14}}>
        <Button type="primary" disabled={disabled||unsupported||!!plan} loading={busy==='prepare'} onClick={prepare}>准备单条{label}清单</Button>
        <Button disabled={!!busy} onClick={()=>work('refresh',async()=>{setPlan(null);setLive(await readLive())})}>重新核对当前版本</Button>
      </Space>
      {plan&&<>
        <Alert showIcon type="info" title={`本次仅${label}「${revision.name}」`} description={`已逐项比对其余 ${plan.others} 条定义，内容一致。基线代数 ${plan.generation}。`}/>
        <p>目标版本　<code>{plan.target.id}</code></p>
        <Space wrap>
          {state==='draft'&&<Button disabled={disabled} loading={busy==='approve'} onClick={()=>advance('approve')}>审核单条清单</Button>}
          {['approved','projection_failed','outcome_unknown'].includes(state)&&<Button disabled={disabled} loading={busy==='project'} onClick={()=>advance('project')}>交换并回读单条清单</Button>}
          {['projected','superseded'].includes(state)&&<Popconfirm title={`确认仅${label}此条定义？`} description={revision.name} okText={`确认${label}`} cancelText="返回核对" onConfirm={()=>advance('activate-item')}>
            <Button type="primary" disabled={disabled} loading={busy==='activate-item'}>激活单条{label}清单</Button>
          </Popconfirm>}
        </Space>
        {plan.target.error&&<Alert type="warning" showIcon title={plan.target.error}/>}
      </>}
    </>}
  </Drawer>;
}
