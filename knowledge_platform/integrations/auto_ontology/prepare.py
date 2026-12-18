"""Prepare explicitly selected metadata for upstream extraction; never query data."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT),str(ROOT/'knowledge_platform/backend')]
from kgsp.openspg import OpenSPGReader


def demo_snapshot():
    path = ROOT / "examples/demo/metadata.json"
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    nodes, edges = [], []
    for table, columns in json.loads(raw).items():
        source = dict(sourceHash=digest, sourcePath=str(path), sourceLocator=table)
        nodes.append(dict(kind="Table", id=table, properties=dict(source, tableName=table.split(":")[1],
                                                                 description="合成表结构，仅用于演示")))
        for name, dtype in columns.items():
            key = table + "." + name
            nodes.append(dict(kind="Column", id=key, properties=dict(source, sourceLocator=key,
                                                                       fieldName=name, dataType=dtype)))
            edges.append(dict(srcType="Table", srcId=table, label="hasColumn", dstId=key))
    return dict(contentHash=digest, nodes=nodes, edges=edges)


def prepare(table_ids,fields=None,*,demo=False):
    bundle = demo_snapshot() if demo else OpenSPGReader().snapshot()['bundle']
    lookup={(n['kind'],n['id']):n for n in bundle['nodes']}
    if not table_ids or len(table_ids)>10:raise ValueError('请选择 1–10 张表')
    field_map=fields if isinstance(fields,dict) else {table_id:fields for table_id in table_ids}
    tables=[];evidence=[];used=set()
    for table_id in table_ids:
        table=lookup.get(('Table',table_id))
        if not table:raise ValueError('表不在已验收快照中')
        p=table['properties'];columns=[]
        selected=field_map.get(table_id)
        for edge in bundle['edges']:
            if (edge['srcType'],edge['srcId'],edge['label'])!=('Table',table_id,'hasColumn'):continue
            node=lookup[('Column',edge['dstId'])];cp=node['properties']
            if selected and cp['fieldName'] not in selected:continue
            used.add(cp['fieldName'])
            columns.append({'id':node['id'],'name':cp['fieldName'],'description':cp.get('columnComment',''),'type':cp.get('dataType','')})
            evidence.append({'id':node['id'],'path':cp.get('sourcePath'),'locator':cp.get('sourceLocator'),'sha256':cp.get('sourceHash')})
        if selected and not columns:raise ValueError('所选表没有匹配字段')
        if len(columns)>40:raise ValueError('上游抽取最多处理 40 列，请通过 --field 显式选择字段')
        if selected and set(selected)!={c['name'] for c in columns}:raise ValueError('部分选定字段不存在')
        tables.append({'id':table_id,'name':p['tableName'],'description':p.get('description',''),'columns':columns})
        evidence.append({'id':table_id,'path':p.get('sourcePath'),'locator':p.get('sourceLocator'),'sha256':p.get('sourceHash')})
    for e in evidence:
        if not e['path'] or not e['sha256'] or hashlib.sha256(Path(e['path']).read_bytes()).hexdigest()!=e['sha256']:
            raise ValueError('源文件已变化或缺少证据，需先同步')
    return {'format':'zhiheng.metadata-only.v1','source':'demo' if demo else 'openspg','snapshot':bundle['contentHash'],'evidence':evidence,
        'limits':['只提供显式所选字段','未提供业务行样本','可空和唯一性未在线核实','生成内容必须进入候选审核'],
        'document':{'data_layer':{'databases':[{'id':'zhiheng.metadata','dialect':'hive','schemas':[{'id':'zhiheng.selected','name':'selected','tables':tables}]}]},'semantic_layer':{}}}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--table',action='append',required=True);p.add_argument('--field',action='append');p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    if args.output.exists():raise SystemExit('输出已存在，不覆盖')
    packet=prepare(args.table,args.field);args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(packet,ensure_ascii=False,indent=2));args.output.chmod(0o600)
    print(json.dumps({'status':'prepared','tables':len(args.table),'evidence':len(packet['evidence']),'llm_calls':0}))
