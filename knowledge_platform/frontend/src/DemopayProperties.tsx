import {useState} from 'react';
import {Descriptions, Empty, Input, Table} from 'antd';
import type {DemopayField, DemopayPropertyRows} from './demopayPropertyRows';
export {readDemopayProperties} from './demopayPropertyRows';

function FieldDetails({row,table}:{row:DemopayField;table:string}){
  return <Descriptions size="small" bordered column={1} items={[
    {key:'table',label:'对象绑定表',children:table?<code>{table}</code>:'未登记'},
    {key:'source',label:'字段依据',children:row.ddl?'本次修订的建表 SQL 原文':'修订属性分组列出此字段，暂无逐字段 DDL 证据'},
    {key:'type',label:'物理类型',children:row.ddl?.type||'待核验'},
    {key:'nullable',label:'可空性',children:'未登记'},
    {key:'groups',label:'属性组原文',children:row.groups.length?row.groups.map(g=><p key={g}>{g}</p>):'未单列所属分组'},
    ...(row.ddl?[{key:'ddl',label:'字段声明',children:<><pre className="fine-definition">{row.ddl.line}</pre>
      <div>{row.ddl.locator}</div>{row.ddl.evidenceId&&<code>{row.ddl.evidenceId}</code>}</>}]:
       [{key:'name',label:'显示名称',children:row.label===row.field?'使用原字段名':'按字段名翻译，业务含义待核验'}]),
  ]}/>;
}

export function DemopayProperties({rows}:{rows:DemopayPropertyRows}){
  const [search,setSearch]=useState('');
  const text=search.trim().toLowerCase();
  const fields=rows.fields.filter(row=>[row.field,row.label,...row.groups.map(g=>g.split(/[：:]/,1)[0])].some(s=>s.toLowerCase().includes(text)));
  return <>
    {rows.fields.length?<><p className="onto-muted">当前修订可识别 {rows.fields.length} 个字段，其中 {rows.fields.filter(field=>field.ddl).length} 个在所附建表 SQL 中有完整字段声明。</p><Input allowClear aria-label="筛选对象属性" placeholder="筛选字段或业务属性" value={search} onChange={e=>setSearch(e.target.value)}/>
      <Table<DemopayField> size="small" rowKey="field" dataSource={fields} pagination={{pageSize:10,showSizeChanger:false}} scroll={{x:620}}
        expandable={{expandedRowRender:row=><FieldDetails row={row} table={rows.table}/>}}
        columns={[{title:'属性',dataIndex:'label'},{title:'物理字段',dataIndex:'field',render:value=><code>{value}</code>},
          {title:'维护',render:()=> '只读'},{title:'枚举',render:()=> '—'}]}/></>:<Empty description="生效修订暂无可逐条展示的属性。"/>}
    {rows.groups.length>0&&<details><summary>属性分组原文（{rows.groups.length} 组）</summary>
      <ul>{rows.groups.map((group,index)=><li key={index}>{group}</li>)}</ul></details>}
  </>;
}
