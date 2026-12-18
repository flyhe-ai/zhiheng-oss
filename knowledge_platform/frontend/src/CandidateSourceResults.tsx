import {useState} from 'react';
import {Button, Card, Select, Tag} from 'antd';
import {CandidateConnections} from './CandidateConnections';
import {CandidateOverview} from './CandidateOverview';

type Row=Record<string,any>;
const name=(r:Row)=>String(r.payload.name||r.semantic_id);
const isEntity=(r:Row)=>r.kind==='term'||r.kind==='doc_entity';
const stateNames:Record<string,string>={pending:'待审核',approved:'已审核 · 未发布',rejected:'已退回'};

export function SourcePicker({batches,value,onChange}:{batches:Map<string,Row[]>;value:string|undefined;onChange:(id:string)=>void}){
  const options=Array.from(batches,([id,rows])=>{
    const first=rows[0];
    const names=rows.filter(r=>r.kind==='doc_metric'||isEntity(r)).map(name);
    const source=first.source_document_name||first.evidence.source_name||'未命名来源';
    const main=rows.find(r=>r.kind==='doc_metric');
    const freshness=first.evidence_status==='stale'?'依据已过期':'';
    const version=String(first.evidence.source_revision||id);
    return {value:id,label:[source,main&&name(main),version.slice(-8),freshness].filter(Boolean).join(' · '),
      search:[source,first.evidence.source_name,version,...names].join(' ').toLowerCase()};
  });
  return <Select aria-label="选择采集批次" placeholder="选择采集批次" showSearch value={value} onChange={onChange} options={options} style={{width:'100%'}}
    filterOption={(query,option)=>Boolean(option?.search.includes(query.trim().toLowerCase()))}/>;
}

export function CandidateSourceResults({rows,role,review}:{rows:Row[];role:string;review:(row:Row)=>void}){
  const [selectedId,select]=useState('');
  const metrics=rows.filter(r=>r.kind==='doc_metric'), entities=rows.filter(isEntity);
  const selected=[...metrics,...entities].find(r=>r.id===selectedId)||metrics[0]||entities[0];
  const source=rows[0];
  if (!source) return null;
  function choices(title:string,items:Row[]){
    return <section className="candidate-kind" aria-label={title}><h3>{title} <small>{items.length}</small></h3>
      {items.length?items.map(item=><Button key={item.id} aria-pressed={item.id===selected?.id} onClick={()=>select(item.id)}
        className={item.id===selected?.id?'candidate-picked':''}>{name(item)}</Button>):<p>本批未提取{title}</p>}
    </section>;
  }
  const metric=selected?.kind==='doc_metric'?selected:null;
  const anchor=metric||(selected?.kind==='doc_entity'?selected:undefined);
  const owned=metric?rows.filter(r=>r.payload.subject_id===metric.semantic_id):[];
  return <>
    <div className="candidate-source-meta">{source.evidence.source_name}{source.source_document_name&&<> · <strong>{source.source_document_name}</strong></>}</div>
    <div className="candidate-kinds">{choices('指标',metrics)}{choices('业务实体',entities)}</div>

    {metric&&<Card size="small" role="region" aria-label="指标详情" title={name(metric)}
      extra={<Tag>{stateNames[metric.state]||metric.state}</Tag>}>
      <p><strong>统计含义　</strong>{metric.payload.description||'本批未提取指标说明'}</p>
      <Button size="small" onClick={()=>review(metric)}>查看指标依据</Button>
      {metric.evidence_status==='stale'&&<Tag color="red">依据已过期</Tag>}
      {anchor&&<CandidateConnections key={anchor.id} anchor={anchor} rows={rows} onChoose={select} review={review}/>}
      {(['doc_rule','doc_property'] as const).map(kind=>{
        const list=owned.filter(r=>r.kind===kind);
        return <section key={kind} className="candidate-metric-lines"><h4>{kind==='doc_rule'?'计算口径':'指标属性'} · {list.length}</h4>
          {list.length?<dl>{list.map(r=><div key={r.id}><dt>{name(r)}</dt><dd>{r.payload.description||String(r.payload.value??'本批未提取说明')}
            {' '}<Button type="link" size="small" onClick={()=>review(r)}>查看依据</Button></dd></div>)}</dl>:<p>本批未提取相关{kind==='doc_rule'?'规则':'属性'}。</p>}
        </section>;
      })}
    </Card>}
    {anchor&&!metric&&<CandidateConnections key={anchor.id} anchor={anchor} rows={rows} onChoose={select} review={review}/>}
    {selected&&isEntity(selected)&&<CandidateOverview key={selected.id} role={role} selectedId={selected.id} onSelect={select} embedded
      options={[{id:selected.id,name:name(selected),source:source.evidence.source_name,url:'/api/ontology/candidates/'+encodeURIComponent(selected.id)+'/overview'}]}/>}
  </>;
}
