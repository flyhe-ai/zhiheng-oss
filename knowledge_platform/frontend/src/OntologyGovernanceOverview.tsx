import React, {useEffect, useMemo, useRef, useState} from 'react';
import {Alert, Button, Card, Col, Descriptions, Divider, Empty, Row, Space, Spin, Statistic, Table, Tag} from 'antd';
import {buildGovernanceView} from './ontologyGovernanceView.mjs';
import './ontology-governance-overview.css';
import {readLiveSnapshot} from './liveRevisionState';
import {LiveOntologyCatalog} from './LiveOntologyCatalog';

type Json = Record<string, any>;
const base = '/api/semantic/v1';
const runStates:Json = {succeeded:'采集完成',failed:'采集失败',queued:'排队中',running:'采集中',interrupted:'运行中断',cancelled:'已取消'};
const changeStates:Json = {added:'新增',changed:'内容变化',missing:'本次未返回'};
const kindNames:Json = {entity:'业务对象',property:'属性',identity:'身份',relation:'关系',lifecycle:'生命周期',rule:'业务规则',action:'动作',metric:'指标',dimension:'维度'};
const reviewGates = [
  {id:'evidence',owner:'数仓开发 / 来源负责人',title:'核实来源与结构事实',checks:'表、字段、类型、注释、分区及 SQL 定位；确认快照版本和内容摘要。',output:'来源证据有效 · 结构差异可按批次复核'},
  {id:'ontology',owner:'本体管理员 / 语义建模人',title:'整理对象与稳定身份',checks:'对象边界、稳定 semantic_id、业务粒度、身份键；候选是映射到现有实体还是拟新增实体。',output:'对象映射明确 · 不按名称自动合并'},
  {id:'business',owner:'业务域负责人',title:'批准业务语义',checks:'实体定义、身份适用范围、关系含义/方向/基数、指标公式/单位/时间/NULL口径、生命周期和动作权限。',output:'逐项业务批准 · 结构事实不代替语义批准'},
  {id:'technical',owner:'数据开发 / 数据质量复核人',title:'验证物理实现',checks:'关联键、类型/NULL、唯一性、覆盖率、孤儿、JOIN扇出；指标做只读独立复算及金额/粒度核对。',output:'SQL、分区范围和验证结果可回查'},
  {id:'release',owner:'语义发布管理员 / 平台负责人',title:'验收固定版本与投影',checks:'审阅 YAML diff 与 hash、依赖状态和各项签核；发布后核对 OpenSPG 项目、版本、节点/关系回读。',output:'只激活通过门禁的固定包 · 失败可阻止激活'},
];

async function get(path:string){
  const response = await fetch(path, {credentials:'same-origin'});
  const value = await response.json();
  if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : '读取治理状态失败');
  return value;
}

export function OntologyGovernanceOverview({
  role, releaseEpoch, onOpenSources, onOpenCandidates, onOpenRevisions, onOpenOntology, onOpenReleases,
}: {
  role:string; releaseEpoch:number; onOpenSources:()=>void; onOpenCandidates:()=>void; onOpenRevisions:()=>void;
  onOpenOntology:()=>void; onOpenReleases:()=>void;
}) {
  const [data,setData] = useState<Json|null>(null);
  const [error,setError] = useState('');
  const [loading,setLoading] = useState(true);
  const [refreshing,setRefreshing] = useState(false);
  const canReview = ['admin','reviewer'].includes(role);

  const ticketRef = useRef(0);
  async function load(refresh=false){
    const ticket=++ticketRef.current;
    if (refresh) setRefreshing(true); else setLoading(true);
    setError('');
    try {
      const results = await Promise.allSettled([
        get('/api/ingestion/sources'), get('/api/ingestion/runs'), get('/api/ontology/candidates'),
        get(base+'/ontology/revisions'), get(base+'/ontology/live-revisions').then(readLiveSnapshot), get('/api/graph/status'),
      ]);
      if(ticket!==ticketRef.current) return;
      const names = ['来源','采集运行','解析候选','本体修订','语义发布','OpenSPG快照'];
      const failed = results.map((r,i)=>r.status==='rejected'?`${names[i]}：${(r as PromiseRejectedResult).reason?.message||'读取失败'}`:'').filter(Boolean);
      const pick = (index:number, fallback:any) => results[index].status==='fulfilled' ? (results[index] as PromiseFulfilledResult<any>).value : fallback;
      const sources = pick(0,{items:[]}).items || [];
      const runs = pick(1,{items:[]}).items || [];
      const candidates = pick(2,{items:[]}).items || [];
      const revisions = pick(3,{items:[]}).items || [];
      const status = results[4].status==='fulfilled' ? (results[4] as PromiseFulfilledResult<any>).value : null;
      const graphStatus = results[5].status==='fulfilled' ? (results[5] as PromiseFulfilledResult<any>).value : null;
      setData({sources,runs,candidates,revisions,status,graphStatus,partialErrors:failed});
      if (failed.length===6) setError(failed.join('；'));
    } catch(e:any) { setError(e.message || '读取治理状态失败'); }
    finally { if(ticket===ticketRef.current){setLoading(false); setRefreshing(false);} }
  }
  useEffect(()=>{void load();return ()=>{++ticketRef.current}},[role,releaseEpoch]);
  const view = useMemo(()=>buildGovernanceView(data||{}),[data]);
  const latestChangeRows = view.recentChanges;
  const initialLoading = loading && !data;
  const activeStatus = !data?.status ? <Tag>状态未知</Tag> : view.hasActiveRelease ? <Tag color="green">已激活</Tag> : <Tag color="gold">尚无激活版本</Tag>;
  const steps = [
    {id:'sources',title:'来源快照',detail:view.sourceCount ? `${view.enabledSourceCount} 个来源启用 · ${view.successfulRunCount} 次成功采集` : '尚未登记来源'},
    {id:'parser',title:'SQL / DDL 解析',detail:view.parserConnected ? `${view.parserCandidates.length} 条目录解析候选` : '数据库元数据采集已有入口，尚未接入本体候选解析'},
    {id:'review',title:'差异与语义审核',detail:`待审业务候选 ${view.documentCandidates.length} · 待审修订 ${view.pendingRevisions.length} · 待分类 ${view.unclassifiedCandidates.length}`},
    {id:'yaml',title:'semantic_layer YAML',detail:'生成差异、审核回写尚未接入'},
    {id:'release',title:'固定版本',detail:view.activeRelease ? `${view.activeRelease} · 代数 ${view.generation}` : (data?.status?'尚无当前发布':'状态未知')},
  ];
  return <div className="ontology-governance-overview">
    <div className="page-heading">
      <div><div className="eyebrow">SOURCE → REVIEW → CANONICAL YAML</div><h1>本体治理总览</h1><p>按来源版本看变化，按业务风险审核，最终维护回 `semantic_layer`。</p></div>
      <Space wrap><Button loading={refreshing} onClick={()=>void load(true)}>刷新治理状态</Button>{canReview&&<Button type="primary" onClick={onOpenSources}>登记 / 查看来源</Button>}</Space>
    </div>
    {error&&<Alert type="error" showIcon title={error} style={{marginBottom:16}}/>}
    {!!data?.partialErrors?.length&&data.partialErrors.length<6&&<Alert type="warning" showIcon title="部分状态暂不可读取" description={data.partialErrors.join('；')} style={{marginBottom:16}}/>}
    <LiveOntologyCatalog snapshot={data?.status??null} loading={loading||refreshing} onManage={onOpenReleases} canReview={canReview}/>
    <Alert className="governance-authority" type="info" showIcon title="权威定义仍是 Git 中的 semantic_layer/*.yaml" description="SQLite 用于保存来源快照索引、候选修订、审核记录和发布回执，不另建一份长期维护的语义真相。Auto Ontology 不计入这条数仓 SQL / DDL 解析流程。"/>
    {initialLoading ? <Card className="governance-loading"><Spin tip="正在读取来源、审核和发布状态…"/></Card> : <>
    <div className="governance-pipeline" aria-label="本体治理流程">
      {steps.map((step,index)=><React.Fragment key={step.id}>
        <div className={'governance-pipeline-step '+(step.id==='yaml'?'is-pending':'')}>
          <span>{String(index+1).padStart(2,'0')}</span><b>{step.title}</b><small>{step.detail}</small>
        </div>{index<steps.length-1&&<i aria-hidden="true">→</i>}
      </React.Fragment>)}
    </div>
    <Card className="governance-review-mechanism" title="单人审核上线：逐项完成五道检查" extra={<Tag color="green">一人可审批并发布</Tag>}>
      <Row gutter={[12,12]}>
        {reviewGates.map((gate,index)=><Col xs={24} md={12} xl={8} key={gate.id}>
          <div className="governance-review-gate">
            <div className="governance-review-gate-heading"><span>{String(index+1).padStart(2,'0')}</span><b>{gate.title}</b></div>
            <div><small>检查职责（同一人可兼任）</small><strong>{gate.owner}</strong></div>
            <div><small>检查内容</small><p>{gate.checks}</p></div>
            <div><small>通过产物</small><p>{gate.output}</p></div>
          </div>
        </Col>)}
      </Row>
      <Alert className="governance-role-gap" type="info" showIcon title="当前按单人治理负责人处理" description="同一位 admin / reviewer 可以核对来源、整理语义、完成只读技术验证，并直接批准和发布；五道门是检查清单，不要求多人分别签字。请把每项结论及其证据记清楚。当前没有按岗位绑定人员；页面展示职责与检查项，具体审核仍以现有知衡操作权限为准。"/>
    </Card>
    <Row gutter={[14,14]} className="governance-kpis">
      <Col xs={12} md={6}><Card><Statistic title="来源" value={view.sourceCount} suffix={<small>个 · {view.enabledSourceCount} 启用</small>}/></Card></Col>
      <Col xs={12} md={6}><Card><Statistic title="待审核业务候选" value={view.documentCandidates.length} suffix={<small>条</small>}/></Card></Col>
      <Col xs={12} md={6}><Card><Statistic title="待审核修订" value={view.pendingRevisions.length} suffix={<small>条</small>}/></Card></Col>
      <Col xs={12} md={6}><Card><div className="governance-release-title">当前发布</div><div className="governance-release-value">{view.activeRelease ? String(view.activeRelease).slice(0,18) : (data?.status?'未激活':'状态未知')}</div>{activeStatus}</Card></Col>
    </Row>
    <Row gutter={[16,16]} align="stretch" className="governance-work-areas">
      <Col xs={24} xl={14}>
        <Card title="最近来源变化" extra={<Button type="link" onClick={onOpenSources}>管理来源版本 →</Button>}>
          <p className="governance-subcopy">这里显示采集器观察到的变化。变化本身只是技术证据，还没有被提升为业务属性、关系或指标口径。</p>
          {loading?<Spin/>:latestChangeRows.length ? <Table<Json> rowKey="row_id" size="small" pagination={{pageSize:5,showSizeChanger:false}} dataSource={latestChangeRows} scroll={{x:650}} columns={[
            {title:'来源',dataIndex:'source_name',width:130,ellipsis:true},
            {title:'对象',dataIndex:'key',render:(value)=> <code>{value}</code>},
            {title:'变化',dataIndex:'state',width:110,render:(value)=><Tag color={value==='missing'?'gold':value==='added'?'blue':'orange'}>{changeStates[value]||value}</Tag>},
            {title:'来源版本',dataIndex:'revision_id',width:150,render:(value)=><code>{value||'—'}</code>},
            {title:'采集状态',dataIndex:'run_state',width:100,render:(value)=><Tag color={value==='succeeded'?'green':'default'}>{runStates[value]||value}</Tag>},
          ]}/>:<Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有可展示的来源变化。登记 DDL / SQL 目录或只读数仓元数据来源后，采集差异会显示在这里。"/>}
        </Card>
      </Col>
      <Col xs={24} xl={10}>
        <Card title="审核边界" className="governance-risk-card">
          <div className="governance-risk-row"><Tag color="blue">可按批次核对</Tag><span>表 / 列新增、删除、类型和注释变化。只确认结构事实，不等于业务语义批准。</span></div>
          <div className="governance-risk-row"><Tag color="gold">逐项业务审核</Tag><span>业务身份、关系方向与基数、指标口径、生命周期和动作权限。</span></div>
          <div className="governance-risk-row"><Tag color="purple">单独发布门禁</Tag><span>修订审核通过后，还需生成 YAML 差异、核对 hash，再固定语义版本。</span></div>
          <Divider/>
          <Alert type="warning" showIcon title="当前缺少 YAML 差异生成与回写" description="此页面不会把来源变化直接写入 semantic_layer，也不会把 Auto Ontology 候选当作数仓解析结果。"/>
        </Card>
      </Col>
    </Row>
    <Row gutter={[16,16]} className="governance-work-areas">
      <Col xs={24} xl={12}>
        <Card title="候选与修订队列" extra={<Space wrap><Button onClick={onOpenCandidates}>查看候选</Button><Button type="primary" onClick={onOpenRevisions}>修订与审核</Button></Space>}>
          <div className="governance-queue-summary">
            <span><b>{view.documentCandidates.length}</b> 文档来源候选 · 待转为语义修订</span>
            <span><b>{view.pendingRevisions.length}</b> 草稿待审</span>
            <span><b>{view.approvedRevisions.length}</b> 已审修订，尚不等于发布</span>
          </div>
          {view.excludedCandidates.length>0&&<Alert style={{marginTop:12}} type="info" showIcon title={`${view.excludedCandidates.length} 条 Auto Ontology / 外部模型候选单独保留`} description="它们不计入本轮 SQL、DDL 与数据库元数据解析工作流。"/>}
          {view.unclassifiedCandidates.length>0&&<Alert style={{marginTop:12}} type="warning" showIcon title={`${view.unclassifiedCandidates.length} 条候选来源类型未分类`} description="先核对来源和版本，再决定是否进入本体治理主链。"/>}
          {view.parserCandidates.length===0&&<p className="governance-muted">当前没有以数据库元数据或 SQL AST 来源标记的本体解析候选；数仓元数据采集入口与解析候选治理目前尚未接成一条流程。</p>}
          {!canReview&&<p className="governance-muted">当前账号可以查看状态；审核操作由管理员或审核人完成。</p>}
        </Card>
      </Col>
      <Col xs={24} xl={12}>
        <Card title="发布与承载" extra={<Button type="link" onClick={onOpenReleases}>查看发布链路 →</Button>}>
          <Descriptions size="small" column={1} items={[
            {key:'yaml',label:'正式定义源',children:<code>semantic_layer/*.yaml</code>},
            {key:'ledger',label:'修订 / 审核账本',children:'知衡 SQLite · 候选、修订、来源与审核回执'},
            {key:'active',label:'当前激活版本',children:view.activeRelease?<><code>{view.activeRelease}</code> · 代数 {view.generation}</>:(data?.status?'尚无激活版本':'状态未知')},
            {key:'spg',label:'OpenSPG 当前快照',children:data?.graphStatus ? <><div>项目 {data.graphStatus.project_id} · {Object.values(data.graphStatus.expected_counts||{}).reduce((sum:any,value:any)=>sum+value,0)} 个节点 / {data.graphStatus.expected_edges} 条关系</div><code>{String(data.graphStatus.content_hash||'').slice(0,16)}</code><div className="governance-muted">可读取已验收快照；尚未核对它是否与上方激活语义版本一致。目标数据漂移未完成全量检查。</div>{data.graphStatus.sources_changed?.length>0&&<Alert style={{marginTop:8}} type="warning" showIcon title={`快照来源有 ${data.graphStatus.sources_changed.length} 项已变化，当前仍显示上次验收内容`}/>}</> : <span>未读取或当前不可用</span>},
          ]}/>
          <div className="governance-footer-actions"><Button onClick={onOpenOntology}>查看对象与关系</Button><Button type="primary" onClick={onOpenReleases}>查看版本 / 发布</Button></div>
        </Card>
      </Col>
    </Row>
    </>}
  </div>;
}
