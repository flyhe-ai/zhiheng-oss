import React, {useEffect, useState} from 'react';
import {Alert, Button, Card, Descriptions, Empty, Space, Table, Tabs, Tag} from 'antd';

type Json = Record<string, any>;
const labels: Json = {entity:'对象', metric:'指标', property:'属性', relation:'关系', rule:'规则', action:'动作'};
const rate = (value: number|null|undefined) => value == null ? '不适用' : (value * 100).toFixed(1) + '%';
async function api(path: string, body?: Json) {
  const response = await fetch('/api/ontology/evaluation' + path, {
    method: body ? 'POST' : 'GET', headers: body ? {'Content-Type': 'application/json'} : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '评测请求无效');
  return result;
}

export function QualityEvaluation({onBack, onConfigure}: {onBack:()=>void, onConfigure:()=>void}) {
  const [suite, setSuite] = useState<Json|null>(null), [selected, setSelected] = useState<Json|null>(null);
  const [runs, setRuns] = useState<Json[]>([]), [run, setRun] = useState<Json|null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [tab, setTab] = useState('samples');
  const [request, setRequest] = useState<Json|null>(null);
  async function refresh() {
    const [data, history] = await Promise.all([api('/suite'), api('/runs')]);
    setSuite(data); setRuns(history.items);
  }
  useEffect(() => {refresh().catch(e=>setError(e.message))}, []);
  async function evaluate() {
    if (!selected || !suite) return;
    setBusy(true); setError('');
    try {
      const body = request && request.case_id === selected.id && request.expected_dataset_hash === suite.dataset_sha256
        ? request : {case_id:selected.id, expected_dataset_hash:suite.dataset_sha256, idempotency_key:crypto.randomUUID()};
      setRequest(body);
      const result = await api('/runs', body);
      // Complete the action before hiding its pane or refreshing history.
      setBusy(false); setRun(result); setTab('results'); await refresh();
    } catch (e:any) {setError(e.message)} finally {setBusy(false)}
  }
  const resultRows = run?.report ? Object.entries(run.report.by_kind).map(([kind, values])=>({kind, ...(values as Json)})) : [];
  return <div className="quality-workspace">
    <div className="page-heading"><div><div className="eyebrow">DOCUMENT QUALITY</div><h1>文档本体质量评测</h1>
      <p>用固定样本检查遗漏、误提取、关系方向与引用定位，保留每次模型回执。</p></div>
      <Space wrap><Button onClick={onBack}>返回文档知识</Button><Button onClick={()=>refresh().catch(e=>setError(e.message))}>刷新评测</Button></Space>
    </div>
    {error && <Alert type="error" title={error} showIcon style={{marginBottom:16}}/>}
    <Alert type="info" title="开发基准 · 标注待人工复核" description="样本全部为合成材料。分数按严格结构匹配计算；引文能定位不等于语义正确，评测不会批准候选或发布图谱。" style={{marginBottom:16}}/>
    {suite && <Space wrap style={{marginBottom:16}}><Tag>{suite.cases.length} 个样本 / 6 种格式</Tag>
      <Tag>版本 {suite.dataset_version}</Tag><Tag>摘要 {suite.dataset_sha256.slice(0,12)}</Tag>
      <Tag color={suite.model.configured?'blue':'gold'}>{suite.model.configured?suite.model.model:'模型待配置'}</Tag>
      <Button onClick={onConfigure}>前往模型配置</Button></Space>}
    <Tabs destroyOnHidden activeKey={tab} onChange={setTab} items={[
      {key:'samples', label:'样本与标注', children:<>
        <Table<Json> rowKey="id" dataSource={suite?.cases||[]} pagination={false} scroll={{x:600}} columns={[
          {title:'样本',dataIndex:'id'}, {title:'格式',dataIndex:'format',render:v=><Tag>{v.toUpperCase()}</Tag>},
          {title:'检查内容',dataIndex:'tags',render:v=>v.join('、')},
          {title:'标注条数',render:(_,row)=>row.expected_items.length},
          {title:'操作',render:(_,row)=><Button onClick={()=>{setSelected(row);setRequest(null);setError('')}}>查看样本</Button>},
        ]}/>
        {selected && <Card title={'合成样本：'+selected.id} style={{marginTop:16}}>
          <p style={{whiteSpace:'pre-wrap'}}>{selected.document}</p>
          <Table<Json> rowKey="id" size="small" dataSource={selected.expected_items} pagination={false} scroll={{x:550}} columns={[
            {title:'类别',dataIndex:'kind',render:v=>labels[v]}, {title:'拟定标注',dataIndex:'name'},
            {title:'归属与关系',render:(_,r)=>[r.subject_id,r.predicate,r.target_id].filter(Boolean).join(' → ')||'—'},
            {title:'原文引用',render:(_,r)=>r.evidence.map((e:Json)=>e.quote).join('；')},
          ]}/>
          {!!selected.expected_uncertainties.length && <p>待确认：{selected.expected_uncertainties.join('；')}</p>}
          <Space wrap style={{marginTop:16}}><Button type="primary" loading={busy} onClick={evaluate}>使用配置模型评测此样本</Button>
            <span className="muted">每次调用一个样本，发送合成正文和现行口径上下文，不发送预期答案。</span></Space>
        </Card>}
      </>},
      {key:'results', label:`评测回执 (${runs.length})`, children:<>
        <Table<Json> rowKey="id" dataSource={runs} pagination={{pageSize:8}} scroll={{x:600}} columns={[
          {title:'样本',dataIndex:'case_id'}, {title:'模型',dataIndex:'model'},
          {title:'状态',render:(_,r)=><Tag color={r.state==='failed'?'red':'blue'}>{r.state==='succeeded'?'评分完成 · 待人工复核':r.state==='running'?'评测中':'调用失败'}</Tag>},
          {title:'耗时',render:(_,r)=>r.elapsed_seconds==null?'—':r.elapsed_seconds+' 秒'},
          {title:'操作',render:(_,r)=><Button onClick={()=>setRun(r)}>查看回执</Button>},
        ]}/>
        {run ? <Card title={'评测回执：'+run.case_id} style={{marginTop:16}}>
          {suite && run.dataset_sha256!==suite.dataset_sha256 && <Alert type="warning" title="这是旧版数据集的回执，请按其固定版本阅读，不与新版本分数直接比较。"/>}
          {run.error && <Alert type="error" title={run.error} style={{marginBottom:16}}/>}
          <Descriptions size="small" column={2} items={[
            {key:'id',label:'记录',children:run.id}, {key:'hash',label:'数据集',children:run.dataset_sha256.slice(0,12)},
            {key:'response',label:'模型回执',children:run.receipt?.response_id||'未收到'},
            {key:'tokens',label:'Token 用量',children:run.receipt?.usage?.total_tokens??'未取得'},
            {key:'citations',label:'逐字引用定位率',children:rate(run.report?.evidence.citation_support_rate)},
            {key:'support',label:'语义支持度',children:'待人工审核'},
          ]}/>
          <Table<Json> rowKey="kind" size="small" dataSource={resultRows} pagination={false} scroll={{x:500}} columns={[
            {title:'类别',dataIndex:'kind',render:v=>labels[v]}, {title:'TP',dataIndex:'tp'}, {title:'FP',dataIndex:'fp'},
            {title:'FN',dataIndex:'fn'}, {title:'精确率',dataIndex:'precision',render:rate}, {title:'召回率',dataIndex:'recall',render:rate},
            {title:'F1',dataIndex:'f1',render:rate},
          ]}/>
          {run.report?.missing_items?.length>0 && <p>漏提取或结构不符：{run.report.missing_items.map((i:Json)=>i.name).join('、')}</p>}
          {run.report?.extra_items?.length>0 && <p>额外提取或结构不符：{run.report.extra_items.map((i:Json)=>i.name).join('、')}</p>}
          {run.report?.state==='invalid' && <Alert type="warning" title={run.report.error}/>}
          <p className="muted">未取得网关单价，费用不估算。失败回执不会自动重放。</p>
          <details><summary>查看输入证据、预测与一致性检查</summary><pre style={{whiteSpace:'pre-wrap',maxHeight:400,overflow:'auto'}}>{JSON.stringify({evidence:run.context?.evidence,prediction:run.prediction,checks:run.report?.consistency_checks},null,2)}</pre></details>
          <Button style={{marginTop:12}} onClick={()=>{setSelected(suite?.cases.find((c:Json)=>c.id===run.case_id)||null);setRequest(null);setTab('samples')}}>新建一次评测</Button>
        </Card> : <Empty description="选择一条回执查看评分与引用"/>}
      </>},
    ]}/>
  </div>;
}
