import {useEffect, useState} from 'react';
import {Alert, Button, Card, Drawer, List, Space, Spin, Table, Tag} from 'antd';
import {releaseApi} from './SemanticReleaseFlow';

type Operation = 'online'|'offline'|'update'|'release'|'unknown';
type Activation = {
  id:number; created:number; generation:number|null; release_id:string; operation:Operation;
  name?:string; revision_id?:string; semantic_id?:string;
};
type Page = {items:Activation[]; next_before:number|null};
type SnapshotRecord = {id:string; name:string; depends_on?:string[]};
type Snapshot = {id:string; content_hash:string; records:SnapshotRecord[]; filtered_by_access:boolean;
  projection:null|{content_hash:string; verified:boolean; project_id:number; node_count:number; edge_count:number}};

const labels:Record<Operation,string> = {
  online:'上线', offline:'下线', update:'更新上线', release:'整版激活', unknown:'操作范围未显示',
};

function ReleaseSnapshot({releaseId,onClose}:{releaseId:string; onClose:()=>void}) {
  const [snapshot,setSnapshot]=useState<Snapshot|null>(null);
  const [error,setError]=useState('');
  useEffect(()=>{
    let current=true;
    releaseApi('/releases/'+encodeURIComponent(releaseId)).then((value:Snapshot)=>{
      if(value.id!==releaseId)throw new Error('返回的快照与所选发布版本不一致。');
      if(current)setSnapshot(value);
    }).catch((e:Error)=>{if(current)setError(e.message)});
    return ()=>{current=false};
  },[releaseId]);
  const names=new Map(snapshot?.records.map(record=>[record.id,record.name]));
  const receipt=snapshot?.projection;
  return <Drawer open title="发布快照" onClose={onClose} size="large">
    <p>生效版本　<code>{releaseId}</code></p>
    {error?<Alert type="error" showIcon title={error}/>:!snapshot?<Spin/>:<>
      {receipt&&receipt.verified&&receipt.content_hash===snapshot.content_hash&&snapshot.filtered_by_access===false&&
        <p>发布时投影回读通过 · SPG 项目 {receipt.project_id} · {receipt.node_count} 个节点 · {receipt.edge_count} 条关系</p>}
      <Table<SnapshotRecord> size="small" rowKey="id" dataSource={snapshot.records} pagination={{pageSize:8,showSizeChanger:false}}
        columns={[{title:'语义定义',dataIndex:'name'},{title:'依赖的定义',render:(_,record)=>
          record.depends_on?.map(id=>names.get(id)).filter(Boolean).join('、')||'—'}]}/>
    </>}
  </Drawer>;
}

export function ReleaseHistory({refreshKey=0,showSnapshots=false,onOpenRevision}:{
  refreshKey?:number; showSnapshots?:boolean; onOpenRevision?:(id:string)=>void;
}) {
  const [cursors,setCursors]=useState<Array<number|null>>([null]);
  const [result,setResult]=useState<Page|null>(null);
  const [error,setError]=useState('');
  const [retry,setRetry]=useState(0);
  const [snapshotId,setSnapshotId]=useState<string|null>(null);
  const cursor=cursors[cursors.length-1];
  useEffect(()=>{setCursors([null])},[refreshKey]);
  useEffect(()=>{
    let current=true;
    setResult(null);
    setError('');
    releaseApi('/release-history?limit=10'+(cursor?'&before='+cursor:'')).then((page:Page)=>{
      if(current)setResult(page);
    }).catch((e:Error)=>{if(current)setError(e.message)});
    return ()=>{current=false};
  },[cursor,retry,refreshKey]);

  return <Card title="发布记录" size="small" extra={<Button size="small" onClick={()=>{setCursors([null]);setRetry(n=>n+1)}}>刷新记录</Button>}>
    {error ? <Alert showIcon type="error" title={error}/> :
      <List loading={!result} dataSource={result?.items||[]} locale={{emptyText:'暂无版本激活记录'}} renderItem={item=>
        <List.Item key={item.id}>
          <div style={{minWidth:0,overflowWrap:'anywhere'}}>
            <Space wrap size="small"><strong>{item.generation===null?'历史版本':`第 ${item.generation} 代`}</strong>
              <Tag color={item.operation==='offline'?'default':item.operation==='unknown'?'default':'blue'}>{labels[item.operation]}</Tag>
              {item.name&&<span>{item.name}</span>}
              <time dateTime={new Date(item.created*1000).toISOString()}>{new Date(item.created*1000).toLocaleString('zh-CN',{hour12:false})}</time>
            </Space>
            <div>生效版本　<code>{item.release_id}</code>{showSnapshots&&item.operation!=='unknown'&&
              <Button type="link" size="small" onClick={()=>setSnapshotId(item.release_id)}>查看发布快照</Button>}</div>
            {item.revision_id&&<div>治理修订　{onOpenRevision?
              <Button type="link" size="small" onClick={()=>onOpenRevision(item.revision_id!)}>{item.revision_id}</Button>:
              <code>{item.revision_id}</code>}</div>}
          </div>
        </List.Item>
      }/>}
    {(cursors.length>1||result?.next_before)&&<Space>
      <Button size="small" disabled={cursors.length===1} onClick={()=>setCursors(c=>c.slice(0,-1))}>上一页</Button>
      <Button size="small" disabled={!result?.next_before} onClick={()=>{if(result?.next_before)setCursors(c=>[...c,result.next_before])}}>下一页</Button>
    </Space>}
    {showSnapshots&&snapshotId&&<ReleaseSnapshot key={snapshotId} releaseId={snapshotId} onClose={()=>setSnapshotId(null)}/>}
  </Card>;
}
