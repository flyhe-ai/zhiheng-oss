import {useEffect,useMemo,useState} from 'react';
import {Alert,Button,Descriptions,Card,Empty,Space,Spin,Tag} from 'antd';
import {request} from './GovernanceExtensions';
import {definitionItems,RevisionDefinition} from './GovernedModelsPanel';
import {matchesLiveDetail,readLiveSnapshot,type LiveRevision,type LiveSnapshot} from './liveRevisionState';
import {revisionEvidenceBlock} from './repositoryOntologyDraft';

import {readDemopayProperties,DemopayProperties} from './DemopayProperties';
import {RevisionRelations,RevisionRelationGraph} from './DemopayRelations';
import {publishedRelationRows} from './publishedRelationRows';
import {ObjectDetailTabs,type DetailTab} from './ObjectDetailTabs';
import {linkedEntityRevisions,propertyTabLabel} from './entityRevisionTabs';

type Revision=Record<string,any>;
const base='/api/semantic/v1/ontology';
export const getLive=async()=>readLiveSnapshot(await request(base+'/live-revisions'));
const kindNames:Record<string,string>={entity:'业务对象',property:'属性',identity:'身份',relation:'关系',
  lifecycle:'生命周期',rule:'业务规则',action:'动作',metric:'指标',dimension:'维度'};

function LinkedRevisions({rows,onOpenRevision}: {rows:LiveRevision[]; onOpenRevision?:(id:string)=>void}){
  return <section aria-label="独立上线的关联修订">
    <h4>独立上线的关联修订（{rows.length}）</h4>
    <ul className="published-linked-revisions">{rows.map(row=><li key={row.revision_id}>
      <Tag>{kindNames[row.kind]}</Tag><strong>{row.name}</strong><code>{row.revision_id}</code>
      {onOpenRevision&&<Button size="small" type="link" onClick={()=>onOpenRevision(row.revision_id)}>查看修订</Button>}
    </li>)}</ul>
  </section>;
}

export function PublishedDefinition({catalog,item,onOpenRevision,tab,onTab,reference,referenceTabs}:{catalog:LiveSnapshot; item:LiveRevision;
  onOpenRevision?:(id:string)=>void; tab:string; onTab:(key:string)=>void; reference?:Revision; referenceTabs:DetailTab[]}){
  const [verified,setVerified]=useState<{opened:LiveSnapshot; selected:LiveRevision; current:LiveSnapshot; revision:Revision}|null>(null);
  const [error,setError]=useState('');
  const view=verified?.opened===catalog && verified.selected===item ? verified : null;
  const detail=view?.revision;
  const [showGraph,setShowGraph]=useState(false);
  useEffect(()=>{
    setVerified(null);
    setShowGraph(false);
    setError('');
    let active=true;
    async function read(){
      try{
        const revision=await request(base+'/revisions/'+encodeURIComponent(item.revision_id));
        const current=await getLive();
        if(!matchesLiveDetail(catalog,current,item,revision))
          throw new Error('生效版本或可见范围已变化，请返回并刷新生效目录。');
        if(active)setVerified({opened:catalog,selected:item,current,revision});
      }catch(e){if(active)setError(e instanceof Error?e.message:'无法读取当前生效定义。')}
    }
    read();
    return ()=>{active=false};
  },[catalog,item]);
  const proof=<>
    {(detail?.evidence||[]).map((e:Revision)=><details key={e.evidence_id}>
      <summary>{e.source_name||'SQL 文件依据'} · {revisionEvidenceBlock(e).locator}</summary>
      {e.quote&&<pre className="fine-definition">{e.quote}</pre>}
      <p>依据编号 <code>{e.evidence_id}</code></p><p>来源版本 <code>{e.commit||e.revision_id}</code></p>
    </details>)}
  </>;
  const definition=detail?.definition||{};
  const demopay=item.kind==='entity'&&item.semantic_id==='biz:demopay_order';
  const properties=useMemo(()=>demopay&&detail?readDemopayProperties(detail.definition,detail.evidence||[]):null,[demopay,detail]);
  const relations=useMemo(()=>item.kind==='entity'&&view
    ? publishedRelationRows(item.semantic_id,view.revision.definition,view.revision.evidence||[],view.current.items)
    : [],[view,item.kind,item.semantic_id]);
  // The old Demopay revision appended historical draft status to its business description.
  // Keep the signed text intact in the evidence tab. Drop only its known editorial suffix here.
  const originalDescription=definition.description;
  const summary=demopay&&typeof originalDescription==='string'
    ? originalDescription.replace(/(?:远端 DDL 标为“开发草稿，未批准线上执行”，)?这条定义仅为待审核候选。[\s]*$/u,'').trim()
    : originalDescription;
  const revisionInfo=detail&&<>
    <Descriptions size="small" column={1} items={[
      {key:'revision',label:'生效修订',children:<code>{detail.id}</code>},
      {key:'dependencies',label:'必要依赖',children:detail.depends_on?.join('、')||'无'},
    ]}/>
    <details><summary>完整结构化定义</summary><pre className="fine-definition">{JSON.stringify(definition,null,2)}</pre></details>
  </>;
  const fields=definitionItems('entity',definition);
  function fieldTable(keys:string[]) {
    const publishedLabels:Record<string,string>={
      business_rules_to_review:'修订记录的业务规则',review_checklist:'审核时的核对清单',source_status:'来源 SQL 状态'
    };
    const rows=fields.filter(row=>keys.includes(row.key)).map(row=>
      demopay&&publishedLabels[row.key]?{...row,label:publishedLabels[row.key]}:row);
    return rows.length?<Descriptions bordered size="small" column={1} items={rows}/>:null;
  }
  const count=(value:unknown)=>Array.isArray(value)?value.length:value&&typeof value==='object'?Object.keys(value).length:0;
  const groupCount=count(definition.attribute_groups);
  const candidateCount=relations.filter(row=>row.kind==='candidate').length;
  const liveCount=relations.length-candidateCount;
  const sourceTab=(key:string)=>referenceTabs.find(row=>row.key===key);
  const refs=reference?.properties?.length||0;
  const linked=useMemo(()=>linkedEntityRevisions(item.semantic_id,view?.current.items||[]),[item.semantic_id,view]);
  const basePropertiesLabel=properties?.fields.length?'属性 '+properties.fields.length:groupCount?'属性 '+(refs?refs+' · ':'')+groupCount+' 组':'属性 '+refs;
  const propertiesLabel=propertyTabLabel(basePropertiesLabel,{
    reference:refs,fields:properties?.fields.length||count(definition.properties),attributes:count(definition.attributes),
    groups:groupCount,revisions:linked.get('properties')?.length||0,
  });
  const referenceLabel=sourceTab('relations')?.label;
  const counts=[candidateCount ? candidateCount+' 项候选' : '',liveCount ? liveCount+' 条已上线' : ''].filter(Boolean);
  const relationsLabel=referenceLabel ? [referenceLabel,...counts].join(' · ') : '关系 '+(counts.join(' · ')||'0');
  const graph=relations.length ? <RevisionRelationGraph rows={relations} name={item.name} onOpenRevision={onOpenRevision}/>
    : <Empty description="此生效修订尚无可绘制的已登记关系。查看关系列表可核对候选说明。"/>;
  const otherRelations=fieldTable(['relations']);
  const relationSection=relations.length ? <>
    {!showGraph&&graph}
    <RevisionRelations rows={relations} onOpenRevision={onOpenRevision}/>
    {otherRelations}
  </> : otherRelations||(!referenceLabel&&fieldTable(['relationship_candidates']));
  const entityTabs:DetailTab[]=[
    {key:'definition',label:'业务定义',children:<>
      <Descriptions bordered size="small" column={1} items={[
        {key:'id',label:'语义标识',children:<code>{item.semantic_id}</code>},
        {key:'type',label:'资产类别',children:kindNames.entity},
        ...fields.filter(row=>['identity','identity_scope','identity_note','grain','physical_table','source_table'].includes(row.key))
      ]}/>
      {revisionInfo}
    </>},
    {key:'properties',label:propertiesLabel,children:properties&&(properties.fields.length>0||properties.groups.length>0)?<DemopayProperties rows={properties}/>:fieldTable(['attribute_groups','properties','attributes'])},
    {key:'relations',label:relationsLabel,children:relationSection},
    {key:'constraints',label:'约束',children:fieldTable(['identity_scope','identity_note','business_rules_to_review','review_checklist','constraints','rules'])},
    {key:'mapping',label:'数据绑定',children:fieldTable(['physical_table','source_table','partition_col','dt_role','mapping','physical','physical_mapping'])},
    {key:'evidence',label:'原文证据',children:<>{demopay&&originalDescription&&<details><summary>审核时的说明原文</summary><p>{originalDescription}</p></details>}{fieldTable(['source_file','source_branch','source_commit','source_sha256','source_status'])}{proof}</>},
    {key:'actions',label:'动作',children:count(definition.actions)>0?fieldTable(['actions']):null},
  ].map(section=>{
    const source=sourceTab(section.key);
    if(section.key==='relations'&&source&&section.children) return {...section,children:<>
      <h4>生效修订</h4>{section.children}<h4>来源参考</h4>{source.children}
    </>};
    const linkedRows=linked.get(section.key);
    return {...section,children:<>
      {source&&<><Tag>来源参考</Tag>{source.children}</>}
      {source&&section.children&&<h4>生效修订</h4>}
      {section.children||(!source&&!linkedRows?.length&&<Empty description={'此修订尚未登记'+section.label.split(' ')[0]}/>)}
      {linkedRows&&<LinkedRevisions rows={linkedRows} onOpenRevision={onOpenRevision}/>}
    </>};
  });
  return <><Card className="fine-detail" role="region" aria-label="生效定义" title={item.name}
    extra={<Space wrap><Tag color="green">{demopay&&detail&&!error?'已审核 · 已上线':'已上线'}</Tag>{detail&&onOpenRevision&&<Button onClick={()=>onOpenRevision(detail.id)}>查看对应治理修订</Button>}</Space>}>
    {error?<Alert type="error" showIcon title={error}/>:!detail?<Spin/>:item.kind==='entity'?<>
      <p>{summary}</p>
      {reference?.business_definition&&reference.business_definition!==definition.description&&<p>来源说明　{reference.business_definition}</p>}
      {reference?.mapping_note&&<Alert type="info" title={reference.mapping_note}/>}
      <ObjectDetailTabs items={entityTabs} selected={tab} onSelect={onTab}/>
    </>:<>{revisionInfo}<RevisionDefinition kind={detail.kind} definition={definition}/><h3>来源证据</h3>{proof}</>}
  </Card>
    {detail&&!error&&item.kind==='entity'&&!reference&&<details className="object-graph-toggle" onToggle={e=>setShowGraph(e.currentTarget.open)}>
      <summary>查看当前对象的关系图</summary>
      {showGraph&&graph}
    </details>}
  </>;
}
