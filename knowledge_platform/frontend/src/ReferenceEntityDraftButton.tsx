import {useState} from 'react';
import {App,Button} from 'antd';
import {request} from './GovernanceExtensions';

export function ReferenceEntityDraftButton({assetId,onOpenRevision}:{
  assetId:string;onOpenRevision:(id:string)=>void;
}){
  const [busy,setBusy]=useState(false);
  const {modal}=App.useApp();
  async function prepare(){
    setBusy(true);
    try{
      const revision=await request('/api/semantic/v1/ontology/reference-entities/'+encodeURIComponent(assetId)+'/draft','POST');
      onOpenRevision(revision.id);
    }catch(error){
      modal.error({title:'未能生成来源修订',content:error instanceof Error?error.message:String(error)});
    }finally{
      setBusy(false);
    }
  }
  return <Button loading={busy} onClick={prepare}>生成来源修订</Button>;
}
