import {useState} from 'react';
import {Alert,Button,Descriptions} from 'antd';
import {request} from './GovernanceExtensions';

type Row=Record<string,any>;

export function CatalogSourceReview({definition}:{definition:Row}){
  const [source,setSource]=useState<Row|null>(null);
  const [loading,setLoading]=useState(false),[error,setError]=useState('');
  async function inspect(){
    setLoading(true);setError('');
    try{
      const model=await request('/api/ontology/model');
      const asset=model.fine_catalog.find((row:Row)=>row.id===definition.reference_asset_id&&row.asset_type==='entity');
      if(!asset||model.content_hash!==definition.reference_model_hash)throw new Error('来源版本已变化，请从语义目录重新生成来源修订。');
      setSource({asset,relations:model.fine_relations.filter((r:Row)=>r.source===asset.id||r.target===asset.id),
        actions:model.actions.filter((a:Row)=>(asset.action_ids||[]).includes(a.id))});
    }catch(e){setError(e instanceof Error?e.message:String(e))}
    finally{setLoading(false)}
  }
  return <div><p>本修订固定来源模型版本，保留来源声明的属性、关系与动作。变更后可从对象目录重新生成修订。</p>
    <Button onClick={()=>source?setSource(null):inspect()} loading={loading}>{source?'收起来源明细':'核对来源明细'}</Button>
    {error&&<Alert type="warning" title={error}/>}
    {source&&<Descriptions bordered size="small" column={1} items={[
      {key:'fields',label:'属性 '+source.asset.properties.length,children:source.asset.properties.map((p:Row)=>p.label+'（'+p.field+'）').join('、')},
      {key:'links',label:'关系 '+source.relations.length,children:<ul>{source.relations.map((r:Row)=><li key={r.id}>{r.source} → {r.label} → {r.target}</li>)}</ul>},
      {key:'actions',label:'动作 '+source.actions.length,children:source.actions.map((a:Row)=>a.label).join('、')||'未登记'},
    ]}/>}
  </div>;
}
