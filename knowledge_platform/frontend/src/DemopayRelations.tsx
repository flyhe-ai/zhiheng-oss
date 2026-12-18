import {useMemo, useState} from 'react';
import {Button, Card, Empty, Pagination, Select, Space, Table, Tag} from 'antd';
import {ModelCanvas} from './Ontology';
import {publishedRelationGraph, type PublishedRelation} from './publishedRelationRows';
import type {DemopayRelation} from './demopayRelationRows';
import './published-relations.css';

function Keys({row}: {row: DemopayRelation}) {
  if (row.declaredKeys) return <>
    <div>起点键　{row.declaredKeys.source.length ? <code>{row.declaredKeys.source.join(' + ')}</code> : '未登记'}</div>
    <div>目标键　{row.declaredKeys.target.length ? <code>{row.declaredKeys.target.join(' + ')}</code> : '未登记'}</div>
  </>;
  return row.keys.length ? <code>{row.keys.join(' + ')}</code> : <span>关联键待核验</span>;
}

function SourceNotes({row}: {row: DemopayRelation}) {
  return <>{row.notes.map(note => <div key={note.id + note.quote}>
    <strong>SQL 文件说明</strong> · {note.source} · {note.locator}
    <blockquote>{note.quote}</blockquote>
  </div>)}</>;
}

function Status({row}: {row: PublishedRelation}) {
  return row.kind === 'live' ? <Tag color="green">已上线关系</Tag> : <Tag color="gold">候选关系</Tag>;
}

function KeysAndCardinality({row}: {row: PublishedRelation}) {
  if (row.kind === 'live') return <>生效目录提供关系端点，关联键与基数见对应关系修订。</>;
  return <><Keys row={row.candidate}/><p>基数声明　{row.candidate.cardinality}</p></>;
}

type JumpToRevision = {onOpenRevision?: (id: string) => void};

function Original({row, onOpenRevision}: {row: PublishedRelation} & JumpToRevision) {
  if (row.kind === 'live') return <p>生效关系修订　<code>{row.revisionId}</code>
    {onOpenRevision && <Button type="link" size="small" onClick={() => onOpenRevision(row.revisionId)}>查看关系修订</Button>}</p>;
  return <><p className="published-relation-original">{row.candidate.original}</p><SourceNotes row={row.candidate}/></>;
}

export function RevisionRelations({rows, onOpenRevision}: {rows: PublishedRelation[]} & JumpToRevision) {
  return <Table<PublishedRelation> size="small" rowKey="id" dataSource={rows}
    pagination={rows.length > 10 ? {pageSize: 10, showSizeChanger: false} : false}
    scroll={{x: 750}} columns={[
      {title: '对象关系', render: (_, row) => <><Status row={row}/>
        {row.kind === 'live' ? <><strong>{row.title}</strong><p>{row.from.label} → {row.to.label}</p></>
          : row.statement ? <span>{row.title}</span> : <span>{row.from.label} → {row.candidate.verb} → {row.to.label}</span>}</>},
      {title: '关联键 / 基数声明', render: (_, row) => <KeysAndCardinality row={row}/>},
      {title: '约束与证据', render: (_, row) => row.kind === 'live' ? <Original row={row} onOpenRevision={onOpenRevision}/> : <>
        {row.candidate.constraint && <p>{row.candidate.constraint}</p>}
        {row.statement && <p>两端对象待确认</p>}
        <details><summary>查看该关系原文</summary><Original row={row} onOpenRevision={onOpenRevision}/></details></>},
    ]}/>;
}

export function RevisionRelationGraph({rows, name, onOpenRevision}: {rows: PublishedRelation[]; name: string} & JumpToRevision) {
  const [scope, setScope] = useState('all');
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<string>();
  const visible = useMemo(() => scope === 'all' ? rows : rows.filter(row => row.scope === scope), [rows, scope]);
  const pageRows = useMemo(() => visible.slice((page - 1) * 6, page * 6), [visible, page]);
  const graph = useMemo(() => publishedRelationGraph(pageRows), [pageRows]);
  const selected = pageRows.filter(row => [row.id, row.from.id, row.to.id].includes(selection || ''));
  const candidates = rows.filter(row => row.kind === 'candidate').length;
  const liveTitleCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const row of rows) if (row.kind === 'live') counts.set(row.title, (counts.get(row.title) || 0) + 1);
    return counts;
  }, [rows]);
  return <Card className="fine-local-graph published-relation-graph" size="small" title={name + ' · 关系图'}>
    <div className="fine-graph-toolbar">
      <Select aria-label="局部图谱范围" value={scope} onChange={value => {
        setScope(value); setPage(1); setSelection(undefined);
      }} options={[
        {value: 'objects', label: '业务对象与订单角色'}, {value: 'semantics', label: '规则、维度与指标'},
        {value: 'all', label: '全部直接关联'},
      ]}/>
      <span>修订内候选 {candidates} 条 · 已上线关系 {rows.length - candidates} 条 · 当前范围 {visible.length} 条</span>
    </div>
    {pageRows.length ? <>
      <ModelCanvas nodes={graph.nodes} edges={graph.edges} fixed={false} onSelect={item => setSelection(item.id)}
        caption="「修订内候选」连接实体与候选说明。「候选关联」和「候选包含」按修订原文展示角色。带「已上线」的连线来自当前生效关系。"/>
      <Pagination size="small" current={page} pageSize={6} total={visible.length} showSizeChanger={false}
        onChange={value => {setPage(value); setSelection(undefined);}} showTotal={count => '共 ' + count + ' 条，每页最多 6 条关联'}/>
      <div className="fine-neighbors">{pageRows.map(row => {
        const label = row.kind === 'live' && (liveTitleCounts.get(row.title) || 0) > 1
          ? row.title + ' · ' + row.from.label + ' → ' + row.to.label + ' · ' + row.revisionId : row.title;
        return <Button key={row.id} size="small"
          aria-label={(row.kind === 'live' ? '查看已上线关系：' : '查看候选关系：') + label}
          aria-pressed={selection === row.id} onClick={() => setSelection(row.id)}>{label}</Button>;
      })}</div>
      {selected.length > 0 && <section aria-label="所选关系详情">{selected.map(row => <div key={row.id}>
        <Space wrap><strong>{row.title}</strong><Status row={row}/></Space>
        {row.kind === 'live' ? <p>{row.from.label} → {row.to.label}</p>
          : row.statement && <p>两端对象待确认</p>}
        <KeysAndCardinality row={row}/><Original row={row} onOpenRevision={onOpenRevision}/>
      </div>)}</section>}
    </> : <Empty description={scope === 'semantics' && candidates === rows.length
      ? '此修订的候选关系未登记规则、维度或指标端点。' : '当前范围没有已登记关系。'}/>}
  </Card>;
}
