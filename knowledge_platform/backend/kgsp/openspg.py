"""Read-only OpenSPG projection access. Local baseline is evidence, never a fallback."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
import httpx
from .kb.service import Problem
from knowledge_platform.integrations.openspg_warehouse.model import COMMON, PROPS, TYPE_LABELS, RELATIONS
from knowledge_platform.integrations.openspg_warehouse.import_warehouse import checked_bundle

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_RUNTIME = ROOT / 'knowledge_platform/integrations/openspg_warehouse/.runtime'
BASE = 'http://127.0.0.1:18887/public/v1/'


def stamp():
    return datetime.now(timezone.utc).isoformat()


def identity(kind, node_id):
    return json.dumps([kind,node_id],ensure_ascii=False,separators=(',',':'))


def relation_scope(label):
    if label=='evidencedBy':return 'evidence'
    if label=='hasDefinitionReview':return 'governance'
    if label in {'mapsToTable','mapsToColumn','hasColumn','hasTable'}:return 'mapping'
    return 'business'


def topic_of(props):
    try:definition=json.loads(props.get('definitionJson','{}'))
    except (ValueError,TypeError):return 'unclassified'
    if not isinstance(definition,dict):return 'unclassified'
    value=definition.get('data_domain') or definition.get('source_data_domain')
    return value if isinstance(value,str) and value else 'unclassified'


class OpenSPGReader:
    def __init__(self, runtime=DEFAULT_RUNTIME, *, transport=None, timeout=12):
        self.runtime=Path(runtime)
        self.transport=transport
        self.timeout=timeout

    def _load(self):
        try:
            state=self.runtime/'sync-state.json'
            key=json.loads(state.read_text())['contentHash'] if state.exists() else (self.runtime/'current').read_text().strip()
            if not re.fullmatch('[0-9a-f]{64}',key):raise ValueError()
            run=self.runtime/key
            bundle=json.loads((run/'bundle.json').read_text())
            project=json.loads((run/'project.json').read_text())
            verification=json.loads((run/'verification.json').read_text())
            checked_bundle(bundle,check_sources=False)
            if (bundle['contentHash']!=key or verification.get('contentHash')!=key
                or verification.get('namespace')!=bundle['namespace'] or project['namespace']!=bundle['namespace']
                or verification.get('projectId')!=project['projectId'] or type(project['projectId']) is not int
                or not verification.get('checks') or not all(c.get('pass') is True for c in verification['checks'])):
                raise ValueError()
            return {'key':key,'bundle':bundle,'project':project,'verification':verification}
        except (OSError,ValueError,KeyError,TypeError):
            raise Problem('SPG 缺少有效的已验收快照，请先完成同步验收。',503) from None

    def _request(self,path,payload=None):
        import os
        if self.transport is None and os.environ.get('ZHOSS_ENABLE_LOCAL_GRAPH')!='1':
            raise Problem('本机图服务默认关闭。',503)
        # Reads are idempotent. Retry transport truncation/timeouts only, not service errors.
        for attempt in range(2):
            try:return self._read_response(path,payload)
            except (httpx.TransportError, json.JSONDecodeError):
                if attempt:raise Problem('SPG 读取中断；未使用本地替代数据。',503) from None

    def _read_response(self,path,payload=None):
        try:
            with httpx.Client(transport=self.transport,timeout=self.timeout,trust_env=False,follow_redirects=False) as client:
                with client.stream('POST' if payload is not None else 'GET',BASE+path,json=payload) as response:
                    response.raise_for_status()
                    raw=bytearray();started=time.monotonic()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw)>12_000_000 or time.monotonic()-started>25:raise ValueError()
                    result=json.loads(raw)
            if isinstance(result,dict) and result.get('success') is False:raise ValueError()
            return result
        except (httpx.TransportError,json.JSONDecodeError):
            raise
        except (httpx.HTTPError,ValueError,TypeError):
            raise Problem('SPG 当前不可读取或响应无效；未使用本地替代数据。',503) from None

    def snapshot(self):
        return self._load()

    def _context(self):
        snapshot=self._load()
        projects=self._request('project')
        if not isinstance(projects,list) or any(not isinstance(x,dict) for x in projects):
            raise Problem('SPG 项目响应无效。',503)
        project=next((p for p in projects if p.get('id')==snapshot['project']['projectId']),None)
        if not project or project.get('namespace')!=snapshot['bundle']['namespace']:
            raise Problem('SPG 项目或命名空间与已验收版本不一致。',409)
        snapshot['project_name']=project.get('name')
        return snapshot

    def _metadata(self,snapshot):
        return {'origin':'openspg_live','project_id':snapshot['project']['projectId'],
                'namespace':snapshot['bundle']['namespace'],'content_hash':snapshot['key'],
                'verified_at':snapshot['verification'].get('verifiedAt'),'read_at':stamp()}

    def status(self):
        snapshot=self._context();bundle=snapshot['bundle']
        changed=[]
        for source in bundle['sources']:
            try:matches=hashlib.sha256(Path(source['path']).read_bytes()).hexdigest()==source['sha256']
            except OSError:matches=False
            if not matches:changed.append(source['path'])
        return self._metadata(snapshot)|{'status':'connected','project_name':snapshot['project_name'],
            'types':[{'kind':kind,'label':label,'baseline_count':bundle['counts'].get(kind,0)} for kind,label in TYPE_LABELS.items()],
            'expected_counts':bundle['counts'],'expected_edges':bundle['edgeCount'],
            'verification_scope':'project_identity_only','target_drift':'not_fully_checked',
            'sources_changed':changed,'auto_ontology':'not_configured','business_instances':False}

    def _kind(self,kind):
        if kind not in TYPE_LABELS:raise Problem('不支持的图谱类型。',400)

    def _query(self,snapshot,dsl,width):
        result=self._request('reason/run',{'projectId':snapshot['project']['projectId'],'dsl':dsl,'params':{}})
        try:
            task=result['task']
            if task['status']!='FINISH':raise ValueError()
            rows=task['resultTableResult']['rows']
            if not isinstance(rows,list) or len(rows)>15000:raise ValueError()
            result=[]
            for row in rows:
                if not isinstance(row,list) or len(row)!=width:raise ValueError()
                decoded=[]
                for value in row:
                    if isinstance(value,str) and value.startswith('"') and value.endswith('"'):value=json.loads(value)
                    if value is not None and not isinstance(value,str):raise ValueError()
                    decoded.append(value)
                result.append(decoded)
            return result
        except (KeyError,TypeError,ValueError):
            raise Problem('SPG 查询未完成或返回结构不符合契约。',503) from None

    def _nodes(self,snapshot,kind,node_ids=None):
        self._kind(kind)
        fields=['id','name',*sorted((COMMON|PROPS[kind])-{'id','name'})]
        condition='' if node_ids is None else ' WHERE '+ ' OR '.join('n.id = '+json.dumps(i,ensure_ascii=False) for i in sorted(node_ids))
        rows=self._query(snapshot,f'MATCH (n:`{snapshot["bundle"]["namespace"]}.{kind}`)'+condition+' RETURN '+','.join('n.'+f for f in fields),len(fields))
        baseline={n['id']:n['properties'] for n in snapshot['bundle']['nodes'] if n['kind']==kind and (node_ids is None or n['id'] in node_ids)}
        items={}
        for row in rows:
            node_id=row[0]
            if not node_id or node_id in items:raise Problem('SPG 返回重复或无效节点标识。',503)
            old=baseline.get(node_id,{})
            # The tested server serializes absent Text fields as "null". A source
            # literal "null" remains intact. A new node's sentinel is ambiguous.
            props={f:v for f,v in zip(fields[1:],row[1:]) if v is not None and not(v=='null' and f not in old)}
            item={'kind':kind,'id':node_id,'key':identity(kind,node_id),'label':props.get('name') or node_id,
                  'properties':props,'topic':topic_of(props),'drift':node_id not in baseline or props!=old}
            items[node_id]=item
        drift=set(items)!=set(baseline) or any(n['drift'] for n in items.values())
        return items,drift

    def nodes(self,kind,search='',page=1,page_size=20,topic='all'):
        self._kind(kind);snapshot=self._context();nodes,drift=self._nodes(snapshot,kind)
        items=[x for x in nodes.values() if search.lower().strip() in (x['id']+' '+x['label']).lower() and (topic=='all' or x['topic']==topic)]
        items.sort(key=lambda x:(x['label'],x['id']))
        start=(page-1)*page_size
        return self._metadata(snapshot)|{'items':items[start:start+page_size],'total':len(items),'page':page,'page_size':page_size,
            'drift':drift,'verification_scope':'selected_node_type','kind':kind}

    def neighborhood(self,kind,node_id,page=1,page_size=6,scope='all'):
        self._kind(kind);snapshot=self._context();primary,drift=self._nodes(snapshot,kind,{node_id})
        if node_id not in primary:raise Problem('SPG 中未找到该节点，可能已删除。',404)
        bundle=snapshot['bundle'];edges=[]
        for (sk,label,tk),name in sorted(RELATIONS.items()):
            if kind not in (sk,tk):continue
            # Skip types not declared by this snapshot (e.g. small contract fixture).
            if sk not in bundle['counts'] or tk not in bundle['counts']:continue
            conditions=[]
            if sk==kind:conditions.append('s.id = '+json.dumps(node_id,ensure_ascii=False))
            if tk==kind:conditions.append('t.id = '+json.dumps(node_id,ensure_ascii=False))
            rows=self._query(snapshot,f'MATCH (s:`{bundle["namespace"]}.{sk}`)-[:{label}]->(t:`{bundle["namespace"]}.{tk}`) WHERE '+ ' OR '.join(conditions)+' RETURN s.id,t.id',2)
            if len({tuple(r) for r in rows})!=len(rows):raise Problem('SPG 返回重复关系。',503)
            for sid,tid in rows:
                if (sk,sid)!=(kind,node_id) and (tk,tid)!=(kind,node_id):continue
                edges.append({'id':json.dumps([sk,sid,label,tk,tid],ensure_ascii=False),
                    'source_type':sk,'source_id':sid,'label':label,'display_label':name,'target_type':tk,'target_id':tid,
                    'source':identity(sk,sid),'target':identity(tk,tid)})
        baseline={(e['srcType'],e['srcId'],e['label'],e['dstType'],e['dstId']) for e in bundle['edges']
                  if (e['srcType'],e['srcId'])==(kind,node_id) or (e['dstType'],e['dstId'])==(kind,node_id)}
        actual={(e['source_type'],e['source_id'],e['label'],e['target_type'],e['target_id']) for e in edges}
        drift=drift or actual!=baseline
        scope_counts={k:sum(relation_scope(e['label'])==k for e in edges) for k in ['business','mapping','evidence','governance']}
        all_total=len(edges)
        edges=[e for e in edges if scope=='all' or relation_scope(e['label'])==scope]
        edges.sort(key=lambda e:e['id']);shown=edges[(page-1)*page_size:page*page_size]
        keys={(kind,node_id)}|{(e['source_type'],e['source_id']) for e in shown}|{(e['target_type'],e['target_id']) for e in shown}
        lookup={}
        for related_kind in sorted({k for k,_ in keys}):
            ids={i for k,i in keys if k==related_kind}
            if related_kind==kind and ids=={node_id}:lookup[kind]=primary;continue
            lookup[related_kind],changed=self._nodes(snapshot,related_kind,ids);drift=drift or changed
        nodes=[]
        for k,i in sorted(keys):
            if i not in lookup[k]:raise Problem('SPG 关系端点缺失，图谱存在漂移。',409)
            nodes.append(lookup[k][i])
        return self._metadata(snapshot)|{'node':primary[node_id],'nodes':nodes,'items':shown,'page':page,'page_size':page_size,
            'total':len(edges),'all_total':all_total,'scope_counts':scope_counts,'scope':scope,'drift':drift,'verification_scope':'selected_neighborhood'}
