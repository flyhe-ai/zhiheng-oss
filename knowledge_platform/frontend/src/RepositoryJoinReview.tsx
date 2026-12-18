import { useEffect, useState } from 'react';
import { Alert, Button, Card, Select, Space, Tag } from 'antd';
import { request } from './GovernanceExtensions';
import { declaredLinksForField, fieldOptions, identityComparison, physicalMappings, rightSourceLabel, selectedJoins } from './repositoryJoinReviewView';
import type { JoinFilter } from './repositoryJoinReviewView';

type Json = Record<string, any>;
const keyText = (value: unknown) => Array.isArray(value)
  ? value.map(key => typeof key === 'string' ? key : JSON.stringify(key)).join(' + ') || '待补充'
  : typeof value === 'string' ? value : value ? JSON.stringify(value) : '待补充';

function originText(origin?: Json | null) {
  return origin ? `${origin.table}.${origin.column}` : '来源未解析';
}

function lineRef(item: Json) {
  return `${item.path}:${item.line}${item.end_line > item.line ? '–' + item.end_line : ''}`;
}

const conclusions: Record<string,string> = {
  distinct_endpoints: '两端物理键可追溯',
  grouped_return: '汇总结果回连',
  same_source: '回连到同一物理字段',
  unresolved_endpoint: '一侧端点待解析',
  not_established: '未建立选中键的端点映射',
  existence_filter: '仅检验匹配记录是否存在',
};
const physicalLabels: Record<string,string> = {
  'ods_ec_saas.ods_fdm_order_items':'商城订单商品明细',
  'ods_ec_saas.ods_fdm_fulfillment_order_items':'履约商品映射',
};
function endpointLabel(qualified: string) {
  return physicalLabels[qualified.slice(0, qualified.lastIndexOf('.'))] ?? qualified;
}

const operationLabels: Record<string,string> = {
  group_by:'分组', distinct:'去重', set_operation:'集合运算', window:'窗口计算', limit:'限量', aggregate:'聚合',
};

function JoinEvidence({join}: {join: Json}) {
  return <details className="join-evidence">
    <summary><Tag color={join.match === 'source_key' ? 'blue' : 'default'}>{
      join.match === 'source_key' ? '命中源键' : join.match === 'unresolved' ? '待解析' : '其他连接'
    }</Tag><strong>{rightSourceLabel(join)} <code>{join.right_alias}</code></strong> · {join.scope_level === 'target_projection' ? '外层' : '内层'} · {conclusions[join.assessment]} · 第 {join.line} 行</summary>
    <p><code>{lineRef(join)}</code></p>
    {!!join.right_sources?.length && <div>右侧物理来源　<code>{join.right_sources.join('、')}</code></div>}
    {!!join.right_operations?.length && <div>右侧处理　{join.right_operations.map((op: string) => operationLabels[op] || op).join('、')}</div>}
    <p>连接条件　{join.join_type}　<code>{join.condition || '未取得条件'}</code></p>
    {(join.pairs || []).map((pair: Json, i: number) => <div className="join-pair" key={i}>
      <div>{pair.focus && <Tag color="blue">选中字段的源键</Tag>}
        <code>{pair.left.name} = {pair.right.name}</code> · 第 {pair.line} 行</div>
      <div>左侧来源　<code>{originText(pair.left.origin)}</code></div>
      <div>右侧来源　<code>{originText(pair.right.origin)}</code></div>
    </div>)}
    {join.assessment === 'grouped_return' && <p>此处按键将分组结果接回目标行。若要登记明细实体关系，还需找到汇总前的明细端点和粒度依据。</p>}
    {join.assessment === 'same_source' && <p>这一对键追溯到同一物理字段，当前证据无法区分两个业务对象。</p>}
    {join.assessment === 'unresolved_endpoint' && <p>另一侧的明细字段尚未定位，需要核查派生表或分支的来源。</p>}
    {join.has_residual && <p>条件还包含其他约束，核对连接时需一并考虑。</p>}
  </details>;
}

function ReviewResults({data, definition}: {data: Json; definition: Json}) {
  const [filter, setFilter] = useState<JoinFilter>('source_key');
  const joins: Json[] = data.joins;
  const hits = selectedJoins(joins, 'source_key');
  const unresolved = selectedJoins(joins, 'unresolved');
  const visible = selectedJoins(joins, filter);
  const declarations: Json[] = Array.isArray(definition.relationship_candidates) ? definition.relationship_candidates : [];
  const declared = declaredLinksForField(declarations, data.field);
  const mappings = physicalMappings(hits);
  const outer = hits.filter(join => join.scope_level === 'target_projection').length;
  return <>
    <h4>可提出的实体关系</h4>
    <p>可确定 {mappings.length} 组跨表物理键映射，当前实体有 {data.approved_relations.length} 条已审核业务关系。</p>
    {mappings.map(({endpoints,evidence}) => <div className="join-pair" key={endpoints.join('|')}>
      <strong>{endpointLabel(endpoints[0])} ↔ {endpointLabel(endpoints[1])}</strong> <Tag color="gold">业务关系待核</Tag>
      <div><code>{endpoints.join(' = ')}</code></div>
      <div>键等值依据　{[...evidence].join('、')}</div>
    </div>)}
    {mappings.length > 0 && <p>同一对物理键的多处引用已合并。正式建模还需核对完整连接条件、实体端点、粒度和基数。</p>}
    <h4>目标字段来源</h4>
    {data.projections.length === 0 && <p>未找到目标列的确定投影。</p>}
    {data.projections.map((p: Json, i: number) => <div key={i}>
      <code>{data.table}.{data.field}</code> ← <code>{p.expression}</code>
      <p>物理来源　<code>{originText(p.origin)}</code> · <code>{lineRef(p)}</code></p>
      {p.steps?.length > 0 && <details><summary>查看中间字段</summary><ol>{p.steps.map((step: Json, j: number) =>
        <li key={j}>{step.name} · 第 {step.line} 行</li>)}</ol></details>}
    </div>)}
    <h4>SQL 连接证据</h4>
    <p>{joins.length} 条 JOIN 中，{hits.length} 条连接的等值条件可追溯到当前字段的物理源键（外层 {outer} 条、内层 {hits.length-outer} 条）。基数、对象粒度与适用范围仍需另行核验。</p>
    <div role="group" aria-label="连接范围"><Space wrap>{([
      ['source_key', `命中源键（${hits.length}）`], ['unresolved', `待解析（${unresolved.length}）`], ['all', `全部 JOIN（${joins.length}）`]
    ] as const).map(([key,label]) => <Button key={key} size="small" aria-pressed={filter===key}
      type={filter===key?'primary':'default'} onClick={()=>setFilter(key)}>{label}</Button>)}</Space></div>
    {!visible.length && <p>此范围没有连接记录。</p>}
    {visible.map(join => <JoinEvidence key={join.id} join={join}/>)}
    <h4>实体关系核对</h4>
    <p>当前实体修订的 {declarations.length} 条关系声明中，{declared.length} 条将 <code>{data.field}</code> 列为起点键。请对照以上连接两端的实体、完整键和粒度。</p>
    {declared.map((link, i) => <div key={i} className="join-pair">
      <strong>{link.relation || link.name || '关系声明'}</strong> <Tag color="gold">待核验</Tag>
      <div>起点键　<code>{keyText(link.source_keys)}</code></div>
      <div>终点键　<code>{keyText(link.target_keys)}</code></div>
      {link.state && <div>{link.state}</div>}
    </div>)}
    <p><b>当前实体已审核的业务关系（{data.approved_relations.length}）</b></p>
    {data.approved_relations.length === 0
      ? <p>当前可见的正式修订中没有该实体的已审核关系，以上 JOIN 均保留为技术证据。</p>
      : <><p>以下是实体级定义。单条 JOIN 是否实现其中某个关系，需要另外核对完整端点与键。</p>
        {data.approved_relations.map((link: Json) => <div key={link.id} className="join-pair">
          <strong>{link.name}</strong> <Tag color="green">已审核</Tag>
          <div>{link.source} → {link.target} · {link.cardinality}</div>
          <div>关系键　<code>{keyText(link.keys)}</code></div>
        </div>)}</>}
  </>;
}

function ReviewRequest({run, field, definition}: {run: Json; field: string; definition: Json}) {
  const [data,setData] = useState<Json | null>(null);
  const [error,setError] = useState('');
  const [attempt,setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    request('/api/semantic/v1/ontology/repository/runs/'+encodeURIComponent(run.id)+'/join-review?field='+encodeURIComponent(field))
      .then(value => {
        if (value.field !== field || value.commit !== run.source.commit || value.table !== run.source.target_table) {
          throw new Error('返回的字段、物理表或提交与当前选择不一致。');
        }
        if(active) setData(value);
      }).catch(e => { if(active) setError(e.message || String(e)); });
    return () => { active=false; };
  }, [run.id, run.source.commit, run.source.target_table, field, attempt]);
  if(error) return <Alert type="warning" showIcon title="暂时无法核对 JOIN" description={error}
    action={<Button size="small" onClick={()=>{ setError(''); setAttempt(i=>i+1); }}>重新读取</Button>}/>;
  return data ? <ReviewResults data={data} definition={definition}/> : <p role="status">正在读取固定提交的 JOIN 依据…</p>;
}

export default function RepositoryJoinReview({run,revision}: {run: Json; revision: Json}) {
  const fields = fieldOptions(run.source);
  const definition = revision.definition;
  const identity: string[] = Array.isArray(definition.identity) ? definition.identity : [];
  const [selection,setSelection] = useState<string>();
  const field = selection && fields.includes(selection) ? selection
    : fields.includes('order_sku_id') ? 'order_sku_id' : fields.find(f => identity.includes(f)) ?? fields[0];
  const candidates: Json[] = (run.result?.items ?? []).filter((c: Json) => c.kind === 'identity');
  return <Card size="small" className="repository-join-review" title="字段身份与实体关系">
    {!field ? <p>此快照缺少目标表字段声明。</p> : <>
      <label htmlFor="join-review-field">选择目标字段　</label>
      <Select id="join-review-field" value={field} showSearch optionFilterProp="label" onChange={setSelection}
        style={{minWidth:'min(220px, 100%)',maxWidth:'100%'}} options={fields.map(value=>({value,label:value}))}/>
      <h4>业务身份对照</h4>
      <p>当前{revision.state === 'approved' ? '已审核' : '待审核'}修订　<code>{keyText(identity)}</code> · {identity.includes(field) ? '包含所选字段' : '未列入身份键'}</p>
      {typeof definition.grain?.order_sku_no_role === 'string' && <p>修订中的 order_sku_no 用途　{definition.grain.order_sku_no_role}</p>}
      {!candidates.length && <p>本次运行没有身份候选可对照。</p>}
      {candidates.map((candidate,i) => {
        const keys: string[] = candidate.fields ?? [];
        const diff = identityComparison(identity,keys);
        return <div key={i}><p>模型服务身份候选　<code>{keyText(keys)}</code></p>
          <p>候选缺少　{diff.omitted.join('、') || '无'}　 ·　候选新增　{diff.added.join('、') || '无'}</p>
        </div>;
      })}
      {run.state==='stale' ? <Alert type="warning" title="提交已变化，请重新探查后核对连接。"/>
        : <ReviewRequest key={run.id+'|'+field+'|'+run.source.commit} run={run} field={field} definition={definition}/>}
    </>}
  </Card>;
}
