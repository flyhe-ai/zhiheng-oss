import {useEffect,useState} from 'react';
import {Button,Spin} from 'antd';
type Row=Record<string,any>;
type Sources={tables:string[];joins:string[];source:string;scope:string};
const label=(row:Row)=>String(row.payload.name||row.semantic_id);

// Use an exact qualified name in a declaration; a shared short name cannot bind a table.
function mentionsTable(entity:Row,table:string){
  const names=String(entity.payload.description||'').replaceAll('`','').match(/[a-z_][a-z0-9_$]*(?:\.[a-z_][a-z0-9_$]*)+/gi)||[];
  return names.some(name=>name.toLowerCase()===table.toLowerCase());
}
export function CandidateConnections({anchor,rows,onChoose,review}:{anchor:Row;rows:Row[];onChoose:(id:string)=>void;review:(r:Row)=>void}){
  const [state,setState]=useState<{id:string;result?:Sources;error?:string}>();
  useEffect(()=>{
    const abort=new AbortController();
    async function load(){
      try{
        const res=await fetch('/api/ontology/candidates/'+encodeURIComponent(anchor.id)+'/source-tables',{signal:abort.signal});
        const data=await res.json();
        if(!res.ok)throw Error(typeof data.detail==='string'?data.detail:'来源查询读取失败');
        if(!abort.signal.aborted)setState({id:anchor.id,result:data});
      }catch(e){if(!abort.signal.aborted)setState({id:anchor.id,error:e instanceof Error?e.message:'来源查询读取失败'});}
    }
    void load();
    return ()=>abort.abort();
  },[anchor.id]);
  const source=state?.id===anchor.id?state:undefined;
  const entities=rows.filter(r=>r.kind==='doc_entity');
  const byId=new Map(rows.filter(r=>r.kind==='doc_entity'||r.kind==='doc_metric').map(r=>[r.semantic_id,r]));
  const relations=rows.filter(r=>r.kind==='doc_relation'&&byId.has(r.payload.subject_id)&&byId.has(r.payload.target_id));
  function end(id:string){
    const row=byId.get(id)!;
    return <Button type="link" size="small" onClick={()=>onChoose(row.id)}>{label(row)}</Button>;
  }
  return <section aria-label="表与业务关系" className="candidate-connections">
    <h3>来源查询读取的表</h3>
    {!source?<Spin size="small"/>:source.error?<p role="alert">{source.error}</p>:
      source.result?.tables.length?<><ul>{source.result.tables.map(table=>{
        const matches=entities.filter(e=>mentionsTable(e,table));
        return <li key={table}><code>{table}</code>{matches.length>0&&<>　实体说明引用 {matches.map(e=><Button key={e.id} type="link" size="small" onClick={()=>onChoose(e.id)}>{label(e)}</Button>)}</>}</li>;
      })}</ul><details><summary>查看查询依据与 JOIN 条件</summary><p>{source.result.source} · {source.result.scope}</p>
        {source.result.joins.map(join=><pre className="fine-definition" key={join}>{join}</pre>)}
      </details></>:<p>{source.result?.scope||'当前来源缺少可核对的物理表。'}</p>}
    <h3>本批提取的业务关系</h3>
    {relations.length?<ul>{relations.map(r=><li key={r.id}>{end(r.payload.subject_id)} → {r.payload.predicate||label(r)} → {end(r.payload.target_id)}
      <div>{r.payload.description} <Button size="small" type="link" onClick={()=>review(r)}>查看关系依据</Button></div></li>)}</ul>:
      <p>本批没有提取到带明确起点和终点的业务关系。</p>}
  </section>;
}
