"""Managed immutable OpenSPG projections, verified by full property roundtrip."""
import json
import httpx
from .kb.service import Problem, encoded
from .semantic_registry import digest

BASE='http://127.0.0.1:18887/public/v1/'
ADAPTER='semantic-projection-v1'


class SemanticProjector:
    def __init__(self,store,transport=None):
        self.store,self.transport=store,transport
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS kp_semantic_projections(
                release_hash TEXT PRIMARY KEY, namespace TEXT UNIQUE NOT NULL,
                project_id INTEGER UNIQUE, adapter TEXT NOT NULL)''')

    def request(self,path,payload=None):
        import os
        if self.transport is None and os.environ.get('ZHOSS_ENABLE_LOCAL_GRAPH')!='1':
            raise Problem('本机图服务默认关闭，需明确启用。',503)
        try:
            with httpx.Client(transport=self.transport,timeout=30,trust_env=False) as client:
                r=client.request('POST' if payload is not None else 'GET',BASE+path,json=payload)
                r.raise_for_status();value=r.json()
                if isinstance(value,dict) and value.get('success') is False:raise ValueError()
                return value
        except Exception:raise Problem('SPG 投影请求未确认成功；请核查目标状态，未自动重写。',503) from None

    def project(self,payload,content_hash):
        ns='ZhihengSemantic'+content_hash[:16]
        owner=self.store.one('SELECT * FROM kp_semantic_projections WHERE release_hash=?',(content_hash,))
        projects=self.request('project')
        if not isinstance(projects,list):raise Problem('SPG 项目列表无效。',503)
        project=next((p for p in projects if p.get('namespace')==ns),None)
        if project:
            if not owner or project['id']!=owner['project_id'] or owner['adapter']!=ADAPTER or project['id']<=5:
                raise Problem('目标项目未登记为本次受管投影，拒绝写入。',409)
        else:
            if owner:raise Problem('已登记投影项目丢失，须人工核查。',409)
            project=self.request('project',{'name':('知衡·实例快照 ' if payload.get('business_instances') else '知衡·正式语义 ')+content_hash[:8],
                'namespace':ns,'description':ADAPTER+':'+content_hash,'userNo':'openspg',
                'tag':'LOCAL','visibility':'PRIVATE','autoSchema':False,
                'config':{'vectorizer':{'type':'mock','name':'mock','model':'no-vector-search',
                        'model_type':'embedding','vector_dimensions':3}}})
            pid=project.get('id')
            if type(pid) is not int or pid<=5:raise Problem('服务未返回新的隔离项目，拒绝写入。',409)
            with self.store.transaction() as db:
                db.execute('INSERT INTO kp_semantic_projections VALUES (?,?,?,?)',(content_hash,ns,pid,ADAPTER))
        pid=project['id']
        # A generic native node retains the complete typed record. No rule,
        # maturity, evidence or permission dependency is dropped into a label.
        def ref(name):
            return {'basicInfo':{'name':{'@type':'SPG_TYPE','identityType':'SPG_TYPE',
                'namespace':None if name=='Text' else ns,'nameEn':name},'nameZh':'语义资产' if name=='SemanticItem' else name},
                'spgTypeEnum':'BASIC_TYPE' if name=='Text' else 'ENTITY_TYPE'}
        def field(name,target):
            return {'basicInfo':{'name':{'@type':'PREDICATE','identityType':'PREDICATE','name':name},'nameZh':name},
                    'objectTypeRef':ref(target),'alterOperation':'CREATE','inherited':False,'advancedConfig':{}}
        current=self.request('schema/queryProjectSchema?projectId='+str(pid))
        if not any(t['basicInfo']['name']['nameEn']=='SemanticItem' for t in current.get('spgTypes',[])):
            schema=ref('SemanticItem')|{'@type':'ENTITY_TYPE','alterOperation':'CREATE',
                'properties':[field(n,'Text') for n in ['kind','maturity','recordJson','releaseHash']],
                'relations':[field('dependsOn','SemanticItem')|{'isDynamic':False}]}
            self.request('schema/alterSchema',{'projectId':pid,'schemaDraft':{'alterSpgTypes':[schema]}})
        vertices=[{'type':ns+'.SemanticItem','id':r['id'],'properties':{
            'id':r['id'],'name':r['name'],'kind':r['kind'],'maturity':r['maturity'],
            'recordJson':encoded(r),'releaseHash':content_hash}} for r in payload['records']]
        edges=[{'srcType':ns+'.SemanticItem','srcId':r['id'],'label':'dependsOn',
                'dstType':ns+'.SemanticItem','dstId':dep,'properties':{}}
               for r in payload['records'] for dep in sorted(set(r.get('depends_on',[])))]
        for i in range(0,len(vertices),80):self.request('graph/upsertVertex',{'projectId':pid,'vertices':vertices[i:i+80]})
        for i in range(0,len(edges),150):self.request('graph/upsertEdge',{'projectId':pid,'edges':edges[i:i+150]})
        receipt={'project_id':pid,'namespace':ns,'content_hash':content_hash,'adapter':ADAPTER,
                 'node_count':len(vertices),'edge_count':len(edges),'business_instances':bool(payload.get('business_instances')),
                 'native_representation':'SemanticItem + kind +完整recordJson；依赖边为dependsOn',
                 'url':f'http://127.0.0.1:18887/#/knowledge/detail/model?projectId={pid}'}
        self.verify(payload,receipt)
        return receipt|{'verified':True}

    def query(self,pid,dsl):
        value=self.request('reason/run',{'projectId':pid,'dsl':dsl,'params':{}})
        try:
            if value['task']['status']!='FINISH':raise ValueError()
            rows=value['task']['resultTableResult']['rows']
            return [[json.loads(x) if isinstance(x,str) and x.startswith('"') and x.endswith('"') else x for x in row] for row in rows]
        except Exception:raise Problem('投影回读未完成或返回格式错误。',503) from None

    def verify(self,payload,receipt):
        h=digest(payload);pid=receipt['project_id'];ns=receipt['namespace']
        owner=self.store.one('SELECT * FROM kp_semantic_projections WHERE release_hash=?',(h,))
        if not owner or owner['project_id']!=pid or pid<=5 or owner['namespace']!=ns or receipt['content_hash']!=h:
            raise Problem('投影归属或摘要不匹配。',409)
        projects=self.request('project')
        if not any(p.get('id')==pid and p.get('namespace')==ns for p in projects):
            raise Problem('投影项目身份已改变。',409)
        rows=self.query(pid,f'MATCH (n:`{ns}.SemanticItem`) RETURN n.id,n.name,n.kind,n.maturity,n.recordJson,n.releaseHash')
        expected={r['id']:r for r in payload['records']}
        if len(rows)!=len(expected) or len({r[0] for r in rows})!=len(rows):raise Problem('投影节点集合不一致。',409)
        for key,name,kind,maturity,raw,release_hash in rows:
            if key not in expected or json.loads(raw)!=expected[key] or (name,kind,maturity,release_hash)!=(expected[key]['name'],expected[key]['kind'],expected[key]['maturity'],h):
                raise Problem('投影属性、证据、成熟度或规则回读不一致。',409)
        edges=self.query(pid,f'MATCH (s:`{ns}.SemanticItem`)-[:dependsOn]->(t:`{ns}.SemanticItem`) RETURN s.id,t.id')
        wanted={(r['id'],d) for r in payload['records'] for d in r.get('depends_on',[])}
        if len(edges)!=len(wanted) or {tuple(e) for e in edges}!=wanted:raise Problem('投影依赖关系回读不一致。',409)
        return {'verified':True,'content_hash':h,'nodes':len(rows),'edges':len(edges)}
