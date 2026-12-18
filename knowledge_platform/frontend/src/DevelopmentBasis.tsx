import React from 'react';
import {Alert,Descriptions,Table,Tag} from 'antd';
type Json=Record<string,any>;
const labels:Json={ready:'可进入 GMV 开发试点',ontology_ready:'可抽取本体候选，不生成指标SQL',unsupported:'超出当前开发范围',needs_discovery:'先核实数据来源',needs_evidence:'待补证据',needs_confirmation:'待确认口径'};
export function DevelopmentBasis({value}:{value:Json}){
 return <>
  <Alert type={value.status==='ready'?'success':'warning'} showIcon title={labels[value.status]||value.status}
   description="基于本地版本化定义和有限规则检查；没有调用模型、查询线上表或执行向量召回。未登记不代表表不存在。"/>
  {value.basis?.length>0&&<Descriptions bordered column={1} size="small" style={{marginTop:16}} items={value.basis.map((x:Json)=>({key:x.label,label:x.label,children:<span style={{overflowWrap:'anywhere'}}>{x.label==='业务对象'?({ec_order_sku:'订单商品',ec_refund:'退款流水'} as Json)[x.value]||x.value:x.label==='审核状态'?({approved:'历史口径已确认，尚未正式发布',pending_time:'成功时间待核实',pending:'待审核'} as Json)[x.value]||x.value:x.value}</span>}))}/>}
  {value.gaps?.map((g:Json)=><Alert key={g.code} style={{marginTop:12}} type="warning" title={g.message}
   description={g.assets?.join('、')}/>) }
  <h3>建议下一步</h3><ol>{value.next_steps?.map((s:string,i:number)=><li key={i}>{s}</li>)}</ol>
  <p><Tag>来源：本地定义与 SQL 元数据快照</Tag><Tag>线上表与数据可用性尚待实际执行核实</Tag></p>
  {value.evidence?.length>0&&<Table<Json> size="small" rowKey={(_,i)=>String(i)} pagination={false} scroll={{x:600}} dataSource={value.evidence}
   columns={[{title:'来源文件',dataIndex:'path'},{title:'定位',dataIndex:'locator'},{title:'版本摘要',dataIndex:'sha256',render:(s:string)=><code>{s?.slice(0,16)}</code>}]}/>}
 </>
}
