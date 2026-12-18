import {useState} from 'react';
import {Alert, Button, Card, Input, Table, Tag} from 'antd';
import type {LiveRevision, LiveSnapshot} from './liveRevisionState';

export function LiveOntologyCatalog({snapshot,loading,onManage,canReview,onRefresh,onInspect,focusSemanticId}:{
  snapshot:LiveSnapshot|null; loading:boolean; onManage?:()=>void; canReview?:boolean;
  onRefresh?:()=>void; onInspect?:(row:LiveRevision)=>void; focusSemanticId?:string;
}) {
  const [search,setSearch]=useState(focusSemanticId||'');
  const [exactFocus,setExactFocus]=useState(!!focusSemanticId);
  const query=search.trim().toLowerCase();
  const rows=(snapshot?.items??[]).filter(item=>exactFocus ? item.semantic_id===focusSemanticId :
    [item.name,item.semantic_id,item.revision_id].some(text=>text.toLowerCase().includes(query)));
  return <Card className="live-model-catalog" title="已治理本体" extra={onRefresh?<Button loading={loading} onClick={onRefresh}>刷新生效目录</Button>:canReview && onManage && <Button onClick={onManage}>管理上线与下线</Button>}>
    {!loading && !snapshot ? <Alert type="warning" showIcon title="上线状态未知" description="读取当前发布清单失败，请刷新治理状态。"/> : <>
      <p>这里列出当前身份可查看、已在生效版本中上线的治理修订。待审核或已审核未上线的定义可在「修订与审核」查看。</p>
      {snapshot && <p>{snapshot.active_release
        ? <>当前生效版本 <code>{snapshot.active_release}</code> · 激活代数 {snapshot.generation} · 可见上线修订 {snapshot.items.length} 项</>
        : '尚无激活版本。'}</p>}
      <Input.Search aria-label="筛选已治理本体" placeholder="按名称、语义 ID 或修订号筛选" value={search} onChange={e=>{setExactFocus(false);setSearch(e.target.value)}} allowClear/>
      <Table<LiveRevision> size="small" rowKey="semantic_id" loading={loading} dataSource={rows}
        scroll={{x:520}} pagination={{pageSize:8,hideOnSinglePage:true}}
        locale={{emptyText:exactFocus?'所选定义未收录于当前可见版本，可清除搜索查看全部。':query?'没有匹配的上线修订':'当前版本没有可见的已上线治理修订'}}
        columns={[
          {title:'业务名称',dataIndex:'name'},
          {title:'语义 ID',dataIndex:'semantic_id',render:v=><code>{v}</code>},
          {title:'生效修订',dataIndex:'revision_id',render:(_,r)=><code title={r.content_hash}>{r.revision_id}</code>},
          {title:'上线状态',render:()=><Tag color="green">已上线</Tag>},
          ...(onInspect?[{title:'定义',render:(_:unknown,item:LiveRevision)=><Button type="link" onClick={()=>onInspect(item)}>查看完整定义</Button>}]:[]),
        ]}/>
    </>}
  </Card>;
}
