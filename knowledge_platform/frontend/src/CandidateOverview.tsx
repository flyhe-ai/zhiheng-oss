import React, {useEffect, useId, useState} from 'react';
import {GovernedModelsPanel} from './GovernedModelsPanel';
import {candidateForm, relationFormFromDeclaration} from './governedOntologyForm';
import {Alert, Button, Card, Select, Space, Spin, Table, Tag} from 'antd';

type Json = Record<string, any>;
type EntityOption = {id:string; name:string; source:string; url:string};

const groups = {
  properties:'属性', relations:'关系', lifecycle:'生命周期', rules:'业务规则',
  actions:'动作', metrics:'指标', dimensions:'维度', analysis:'SQL 属性与分析',
};
const states:Record<string,string> = {pending:'待审核', approved:'已审核 · 未发布', rejected:'已退回', preview:'已抽取 · 未登记'};
const cardinality:Record<string,string> = {one_to_many:'一对多', many_to_one:'多对一', one_to_one:'一对一', many_to_many:'多对多'};

function Evidence({items = []}:{items?:Json[]}) {
  if (!items.length) return null;
  return <details style={{overflowWrap:'anywhere'}}>
    <summary>查看原文与位置</summary>
    {items.map((item, index) => <div key={index} style={{margin:'8px 0'}}>
      {item.quote && <blockquote style={{margin:'4px 0'}}>{item.quote}</blockquote>}
      <small>{[item.path || item.source_name, item.locator, item.line && `第 ${item.line} 行`].filter(Boolean).join(' · ')}</small>
      {item.sha256 && <div><small>SHA-256 {item.sha256}</small></div>}
    </div>)}
  </details>;
}

function CandidateEvidence({item}:{item:Json}) {
  return <>
    {item.state && <Tag color={item.state === 'rejected' ? 'red' : 'default'}>{states[item.state] || item.state}</Tag>}
    {item.decision_reason && <div>{item.decision_reason}</div>}
    {item.decision_note && item.decision_note !== item.decision_reason && <div>{item.decision_note}</div>}
    {item.evidence?.check?.message && <small>{item.evidence.check.message}</small>}
    <Evidence items={item.evidence ? [...(item.evidence.refs || []), item.evidence] : []}/>
  </>;
}

function endpoint(value?:Json) {
  if (!value) return '端点待确认';
  const table = [value.table, value.field].filter(Boolean).join('.');
  return value.label && table ? `${value.label}（${table}）` : value.label || table || '端点待确认';
}

function condition(value:unknown) {
  if (!value || (Array.isArray(value) && !value.length)) return '未声明关联键';
  if (typeof value === 'string') return value;
  if (!Array.isArray(value) && typeof value === 'object' && 'left' in value && 'right' in value) {
    return `${value.left} ↔ ${value.right}`;
  }
  if (Array.isArray(value)) {
    return value.map(pair => Object.entries(pair).map(([key, field]) => `${key}: ${field}`).join(' / ')).join('；');
  }
  return JSON.stringify(value);
}

function RelationTable({items, domain = false, onOrganize}:{items:Json[]; domain?:boolean; onOrganize?:(row:Json)=>void}) {
  return <Table<Json> size="small" rowKey="id" dataSource={items} pagination={false} scroll={{x:780}} columns={[
    {title:'关系', width:205, render:(_, row) => <><b>{row.payload?.name || row.name || row.payload?.predicate || ({joins:'表关联',foreign_keys:'外键声明',semantic_fk:'语义关联'} as Json)[row.kind]}</b>
      {row.condition?.cardinality && <div>{cardinality[row.condition.cardinality] || row.condition.cardinality}（来源声明）</div>}
      {row.outside_query_scope && <Tag>对端暂不在查询范围</Tag>}</>},
    {title:'两端与方向', width:250, render:(_, row) => <>{endpoint(row.source)}<div>↓ {endpoint(row.target)}</div></>},
    {title:'连接依据', render:(_, row) => <>
      {(row.condition || (row.source?.field && row.target?.field)) && <div><code>{row.condition ? condition(row.condition) : `${row.source.field} ↔ ${row.target.field}`}</code></div>}
      <div>{row.payload?.description || (!row.condition && !row.source?.field && '未声明关联键')}</div>
      {domain ? <><Tag>已有声明 · 待核验</Tag><Evidence items={row.evidence}/></> : <CandidateEvidence item={row}/>}
      {onOrganize && !row.outside_query_scope && <Button size="small" type="link" onClick={()=>onOrganize(row)}>按这条声明整理</Button>}
    </>},
  ]}/>;
}

function sourceSide(parts:Json[]) {
  return parts.map(part => `${part.alias || '无别名'} · ${part.tables.join('、') || '派生输入'}`).join(' / ');
}

function OverviewBody({data,role}:{data:Json,role:string}) {
  const [seed,setSeed]=useState<Json>();
  const canEdit=['admin','reviewer'].includes(role);
  function startDeclaredRelation(row:Json) {
    const values = relationFormFromDeclaration(row);
    if (!values) return;
    const ref = row.evidence?.[0];
    setSeed({
      values,
      note: [endpoint(row.source) + ' → ' + endpoint(row.target),
        [ref?.path, ref?.locator].filter(Boolean).join(' · '),
        '请核对声明中的关联字段和基数，选择已审核的对象并绑定原文。'].filter(Boolean).join('。'),
      search: ref?.path?.split('/').pop() || '',
    });
  }
  function start(kind:string,item?:Json){
    const docs=item?.evidence?.refs||[];
    const field=item?.field;
    const values:Json=item?.payload?candidateForm(item):{name:'',evidence_ids:[]};
    const hint=kind==='relation'?'根据证据选择已审核的起点和终点，并核对关联键。':'核对字段与原文后保存待审修订。';
    setSeed({
      values:{...values,kind,field:field?.name||values.field,data_type:field?.type,
        description:values.description||field?.description},
      blocks:docs.filter((r:Json)=>r.evidence_id).map((r:Json)=>({id:r.evidence_id,locator:r.locator,text:r.quote})),
      origin:item?.state&&item.state!=='preview'?item.id:undefined,
      note:[data.entity.payload.name,hint,kind==='property'&&field?.description&&!values.description?'业务说明预填自来源字段注释。':''].filter(Boolean).join(' · '),
      search:(data.tables[0]?.name||data.code_assets[0]?.id||'').split('.').pop()
    });
  }
  const [allFields,setAllFields] = useState(false);
  const sectionId = useId();
  const jump = (key:string) => document.getElementById(`${sectionId}-${key}`)?.scrollIntoView({block:'start'});
  const {entity, groups:sections, tables, code_assets:assets, domain_relations:domain, sql_lineage:lineage} = data;
  const byName = new Map<string,Json>();
  // Only compare a document property to a field with the same name on its exact source table.
  if (entity.kind === 'doc_entity') for (const asset of assets) for (const field of asset.fields || []) byName.set(field.name, field);
  const propertyRows:Json[] = sections.properties.map((item:Json) => ({...item, field:item.field || byName.get(item.payload.name)}));
  const mapped = new Set(propertyRows.map(row => row.field?.id || row.field?.name));
  const sourceFields:Json[] = entity.kind === 'doc_entity' ? [...byName.values()] : tables.flatMap((table:Json) => table.fields);
  const missingFields = sourceFields.filter(field => !mapped.has(field.id || field.name));
  if (allFields) propertyRows.push(...missingFields.map(field=>({id:`source:${field.id || field.name}`,field})));
  const title = assets[0]?.label || entity.payload.name || entity.semantic_id;
  return <Space orientation="vertical" size={12} style={{display:'flex', marginTop:14}}>
    <Card size="small" title={title} extra={<Tag color="cyan">{entity.kind === 'doc_entity' ? '文档抽取' : 'Auto Ontology'}</Tag>}>
      <p>{entity.payload.description || '本批次未生成对象说明'}</p>
      <p><b>来源</b>　{entity.evidence.source_name}{entity.evidence_status === 'stale' && <Tag color="red">依据已过期</Tag>}</p>
      <div><b>来源表</b>　{(tables.length ? tables.map((t:Json)=>t.name) : assets.map((a:Json)=>a.id)).join('、') || '未映射来源表'}</div>
      <div><b>唯一标识</b>　{entity.payload.identity?.join?.(' + ') || '本批次未生成唯一标识'}</div>
      {tables.filter((table:Json) => table.pk.length).map((table:Json) => <div key={table.id}>来源模型主键声明　<code>{table.name} · {table.pk.join(' + ')}</code></div>)}
      {assets.filter((asset:Json) => asset.grain || asset.primary_key?.length).map((asset:Json) => <div key={asset.id}>
        代码目录声明 {asset.grain && <>粒度 <code>{asset.grain}</code>　</>}{asset.primary_key?.length ? <>标识 <code>{asset.primary_key.join(' + ')}</code>　</> : null}
        <Tag>唯一性待验</Tag><Evidence items={[asset.source]}/>
      </div>)}
      <CandidateEvidence item={entity}/>{canEdit&&entity.state!=='rejected'&&entity.evidence_status!=='stale'&&<Button onClick={()=>start('entity',entity)}>整理对象定义</Button>}
    </Card>
    <Space wrap size={[6,6]} aria-label="跳到总览章节">{Object.entries(groups).filter(([key])=>entity.kind!=='doc_entity'||sections[key].length||key==='properties'||key==='relations').map(([key,label]) =>
      <Button key={key} size="small" onClick={()=>jump(key)}>{label} {sections[key].length}{key==='relations' && domain.length ? ` + ${domain.length} 已有` : ''}</Button>)}</Space>
    <Card id={`${sectionId}-properties`} style={{scrollMarginTop:72}} size="small" title={`属性对照 · ${sections.properties.length} 条抽取结果`}
      extra={missingFields.length > 0 && <Button size="small" onClick={()=>setAllFields(!allFields)}>{allFields?'仅看抽取结果':`展开其余 ${missingFields.length} 个来源字段`}</Button>}>
      {assets.some((asset:Json)=>asset.source_changed) && <Alert type="warning" title="字段目录快照与当前加工 SQL 版本不同，请对照依据中的版本。"/>}
      {propertyRows.length ? <Table<Json> size="small" rowKey="id" dataSource={propertyRows} pagination={false} scroll={{x:720}} columns={[
        {title:'字段 / 类型', width:180, render:(_, row) => <><code>{row.field?.name || row.payload?.name}</code><div>{row.field?.type || ''}</div></>},
        {title:'模型定义', width:280, render:(_, row) => row.payload ? <><b>{row.payload.name}</b><div>{row.payload.description || '模型未填写说明'}</div></> : '本批次未抽取'},
        {title:'来源字段原文', render:(_, row) => <><div>{row.field?.description || '未取得字段注释'}</div>
          <Evidence items={row.field?.source ? [row.field.source] : []}/><CandidateEvidence item={row}/>{canEdit&&entity.evidence_status!=='stale'&&row.state!=='rejected'&&<Button size="small" type="link" onClick={()=>start('property',row)}>整理属性</Button>}</>},
      ]}/> : <p className="muted">本批次未抽取属于此实体的属性。</p>}
    </Card>
    <Card id={`${sectionId}-relations`} style={{scrollMarginTop:72}} size="small" extra={canEdit&&<Button size="small" onClick={()=>start('relation')}>补充实体关系</Button>} title={`实体关系 · ${sections.relations.length} 条抽取结果`}>
      {sections.relations.length ? <RelationTable items={sections.relations}/> : <p className="muted">本批次未抽取实体关系。</p>}
      {!!domain.length && <><h4>已有领域关系声明 · {domain.length}</h4><RelationTable items={domain} domain onOrganize={canEdit && entity.evidence_status!=='stale' ? startDeclaredRelation : undefined}/></>}
      {!!lineage.length && <><h4>加工 SQL JOIN · {lineage.length}</h4><p className="muted">展示静态读取到的加工关联。关系基数与唯一性待验证。</p>
        <Table<Json> size="small" rowKey="id" dataSource={lineage} pagination={false} scroll={{x:780}} columns={[
          {title:'加工步骤', width:305, render:(_, row) => <><div>{sourceSide(row.left)}</div><div>↓ {row.type}</div><b>{sourceSide([row.right])}</b></>},
          {title:'连接条件与来源', render:(_, row) => <><code style={{whiteSpace:'pre-wrap'}}>{row.condition || '未写 ON / USING'}</code><Evidence items={[row.evidence]}/></>},
        ]}/></>}
    </Card>
    {(Object.entries(groups).filter(([key])=>key !== 'properties' && key !== 'relations' && (entity.kind!=='doc_entity'||sections[key].length))).map(([key,label]) =>
      <Card id={`${sectionId}-${key}`} style={{scrollMarginTop:72}} size="small" key={key} title={`${label} · ${sections[key].length}`}>
        {sections[key].length ? sections[key].map((item:Json) => <div key={item.id} style={{marginBottom:10}}>
          <b>{item.payload.name}</b><div>{item.payload.description || '模型未填写说明'}</div>
          {item.payload.value != null && <div>{String(item.payload.value)}</div>}
          {item.payload.sql && <pre className="fine-definition">{item.payload.sql}</pre>}<CandidateEvidence item={item}/>
        </div>) : <span className="muted">本批次未抽取。</span>}
      </Card>)}
    {seed&&<GovernedModelsPanel role={role} seed={seed} autoOpen onDismiss={()=>setSeed(undefined)}/>}
    <details><summary>查看本批次实体结构</summary><pre className="fine-definition">{JSON.stringify({entity:entity.payload,...Object.fromEntries(Object.entries(sections).map(([key,items])=>[key,(items as Json[]).map(item=>item.payload)]))},null,2)}</pre></details>
  </Space>;
}

export function CandidateOverview({options, role, selectedId, onSelect,embedded=false}:{embedded?:boolean;options:EntityOption[]; role:string; selectedId?:string; onSelect:(id:string)=>void}) {
  const active = options.find(option => option.id === selectedId) || options[0];
  const url = active?.url;
  const [result, setResult] = useState<{url:string; data?:Json; error?:string}|null>(null);
  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    async function load(path:string) {
      try {
        const response = await fetch(path,{signal:controller.signal});
        const data = await response.json();
        if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '读取实体总览失败');
        if (!controller.signal.aborted) setResult({url:path,data});
      } catch (error) {
        if (!controller.signal.aborted) setResult({url:path,error:error instanceof Error ? error.message : '读取实体总览失败'});
      }
    }
    void load(url);
    return () => controller.abort();
  }, [url]);
  return <Card className="candidate-overview" title={embedded?"实体详情":"实体总览"} style={{marginTop:16}}>
    {active ? <>
      {!embedded&&<Select aria-label="选择实体" showSearch optionFilterProp="label" value={active.id} onChange={onSelect} style={{width:'100%'}}
        options={options.map(option=>({value:option.id,label:`${option.name} · ${option.source}`}))}/>}
      {result?.url !== url ? <div style={{padding:18}}><Spin/></div> : result?.error ? <Alert style={{marginTop:12}} type="error" title={result.error}/> : result?.data && <OverviewBody key={url} data={result.data} role={role}/>}
    </> : <p className="muted">当前没有可查看的实体候选。</p>}
  </Card>;
}
