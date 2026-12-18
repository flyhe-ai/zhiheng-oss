"""Read-only source adapters. Definitions are evidence, never query authorization."""
import hashlib
import json
import re
from datetime import datetime, timezone
import time
from urllib.parse import urlparse
import httpx
from .model_service import macos_keychain
from .kb.connectors import Item
from .kb.service import Problem,encoded

EXCLUDED='dwd_ec.dwd_trade_df_order_detail'
TABLE=re.compile(r'(?:dwd_ec|dws_ec|dim_ec|ods_[a-z0-9_]+)\.[a-z_][a-z0-9_]*\Z')


class AccessDenied(Problem):
    pass


class IntegrationCredentials:
    def __init__(self,home,backend=None):
        self.backend=backend if backend is not None else macos_keychain();self.memory={}
        self.service='zhiheng-oss.integrations:'+hashlib.sha256(str(home.resolve()).encode()).hexdigest()[:16]

    def set(self,key,value):
        if self.backend:
            try:
                self.backend.set_password(self.service,key,value)
                self.memory.pop(key,None)
                return
            except Exception:pass
        self.memory[key]=value

    def get(self,key):
        if key in self.memory:return self.memory[key]
        try:return self.backend.get_password(self.service,key) if self.backend else None
        except Exception:return None


def validate_config(provider,config):
    if provider=='warehouse':
        if set(config)!={'tables'} or not isinstance(config['tables'],list) or not 1<=len(config['tables'])<=100:
            raise Problem('数仓元数据来源需显式选择1–100张表。',400)
        tables=config['tables']
        if any(not isinstance(t,str) or not TABLE.fullmatch(t) or t==EXCLUDED for t in tables):
            raise Problem('表名不在授权电商元数据范围，或属于已排除来源。',400)
        return {'tables':sorted(set(tables))}
    if provider!='metabase':raise Problem('不支持该来源类型。',400)
    allowed={'base_url','card_ids','dashboard_ids','database_ids','dashboard_discovery','recent_days','include_archived'}
    if set(config)-allowed:raise Problem('Metabase配置含不支持字段。',400)
    parsed=urlparse(config.get('base_url',''))
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
        or parsed.path not in {'','/'} or parsed.scheme!='https'):
        raise Problem('请使用可信HTTPS Metabase入口。',400)
    out={'base_url':config['base_url'].rstrip('/')}
    for field,maximum in [('card_ids',100),('dashboard_ids',100),('database_ids',20)]:
        values=config.get(field,[])
        if not isinstance(values,list) or len(values)>maximum or any(type(v) is not int or v<=0 for v in values):
            raise Problem('Metabase对象范围必须是有界正整数ID列表。',400)
        out[field]=sorted(set(values))
    discovery=config.get('dashboard_discovery',False)
    if type(discovery) is not bool:raise Problem('Metabase看板自动发现开关无效。',400)
    out['dashboard_discovery']=discovery
    recent_days=config.get('recent_days',90)
    if type(recent_days) is not int or not 1<=recent_days<=3650:raise Problem('Metabase最近使用窗口必须是1–3650天。',400)
    out['recent_days']=recent_days
    include_archived=config.get('include_archived',False)
    if type(include_archived) is not bool:raise Problem('Metabase归档看板开关无效。',400)
    out['include_archived']=include_archived
    if not discovery and not any(out[f] for f in ['card_ids','dashboard_ids','database_ids']):raise Problem('请显式选择Metabase对象范围或启用全部看板发现。',400)
    return out


def sql_lineage(query, *, include_joins=False):
    import sqlglot
    from sqlglot import exp
    if not isinstance(query,str) or not query.strip():return {'status':'unsupported_sql','tables':[],
        'requires_dwd_dws_modeling':None,'executed':False,'approved':False}
    templated=bool(re.search(r'\{\{|\[\[',query))
    # Parser-only substitution. Never execute this surrogate or infer runtime
    # parameter values from it; original SQL remains immutable evidence.
    parsed=re.sub(r'\{\{[^{}]+\}\}',"'__METABASE_PARAMETER__'",query).replace('[[','').replace(']]','') if templated else query
    for dialect in ['trino','mysql','spark']:
        try:
            trees=sqlglot.parse(parsed,read=dialect)
            references=[t for tree in trees if tree for t in tree.find_all(exp.Table) if t.db]
            extra = {}
            if include_joins:
                if len(trees) != 1 or not isinstance(trees[0], exp.Query):
                    continue
                # Metadata tables document partition checks, not physical rows read by this report.
                references = [table for table in references if not table.name.endswith('$partitions')]
                joins = []
                for join in trees[0].find_all(exp.Join):
                    predicate = join.args.get('on')
                    if predicate is None:
                        continue
                    terms = list(predicate.flatten()) if isinstance(predicate, exp.And) else [predicate]
                    if all(isinstance(term, exp.EQ) and all(
                        isinstance(side, exp.Column) and side.table for side in (term.this, term.expression)
                    ) for term in terms):
                        joins.append(predicate.sql(dialect=dialect, comments=False))
                extra['joins'] = list(dict.fromkeys(joins))
            tables=sorted({t.db+'.'+t.name.removesuffix('$partitions') for t in references})
            qualified=sorted({'.'.join(p for p in [t.catalog,t.db,t.name.removesuffix('$partitions')] if p) for t in references})
            return {'status':('static_template_parsed' if templated else 'static_parsed') if tables else 'no_physical_tables',
                'tables':tables,'qualified_tables':qualified,'dialect':dialect,'parameter_values_resolved':False,
                'requires_dwd_dws_modeling':any(t.split('.')[0].startswith('ods_') for t in tables) if tables else None,
                'executed':False,'approved':False,**extra}
        except Exception:continue
    return {'status':'unsupported_sql','tables':[],'requires_dwd_dws_modeling':None,'executed':False,'approved':False}


def normalize_dataset_query(query):
    """Keep original evidence; support current Metabase native-stage representation."""
    if not isinstance(query,dict):raise Problem('Metabase查询定义格式无效。',502)
    if query.get('type') in {'native','query'}:return query
    stages=query.get('stages',[])
    if query.get('lib/type')=='mbql/query' and isinstance(stages,list) and len(stages)==1 and isinstance(stages[0],dict) and stages[0].get('lib/type')=='mbql.stage/native':
        stage=stages[0];native=stage.get('native')
        if isinstance(native,str):return {'type':'native','database':query.get('database'),
            'native':{'query':native,'template-tags':stage.get('template-tags',{})}}
        if isinstance(native,dict) and isinstance(native.get('query'),str):return {'type':'native','database':query.get('database'),'native':native}
    return query


def collect(provider,config,warehouse,credential,transport=None):
    config=validate_config(provider,config);items=[]
    def add(key,value,native_version=None):
        raw=encoded(value).encode()
        items.append(Item(key,raw,str(native_version or hashlib.sha256(raw).hexdigest())))
    if provider=='warehouse':
        for table in config['tables']:
            describe=getattr(warehouse,'describe_metadata',warehouse.describe)
            rows=describe(table)
            if not rows:raise Problem('数仓未返回完整表结构，本次不更新来源快照。',502)
            add('table-'+table+'.json',{'kind':'table','external_id':table,'engine':'ec/Spark',
                'table':table,'columns':rows,'scope':'metadata_only','business_rows_collected':False})
        return items
    if not credential:raise Problem('Metabase凭据不可用，请在来源配置中保存。',409)
    with httpx.Client(transport=transport,timeout=30,trust_env=False,follow_redirects=False) as client:
        def get_json(path):
            try:
                with client.stream('GET',config['base_url']+'/api/'+path,headers={'X-API-Key':credential}) as response:
                    if response.status_code==403:raise AccessDenied(f'Metabase 拒绝读取 {path}（HTTP 403）。',502)
                    if response.status_code!=200:raise Problem('Metabase只读读取未成功（HTTP '+str(response.status_code)+'），保留上次快照。',502)
                    raw=bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw)>10_000_000:raise Problem('Metabase响应超出10MB限制。',413)
                value=json.loads(raw)
                return value
            except Problem:raise
            except Exception:raise Problem('Metabase连接或响应无效；未跳过TLS验证，未重试或推断删除。',502) from None
        def get(path):
            value=get_json(path)
            if not isinstance(value,dict):raise Problem('Metabase对象响应格式无效。',502)
            return value
        def get_many(path):
            value=get_json(path)
            if isinstance(value,list):return value
            if isinstance(value,dict) and isinstance(value.get('data'),list):
                data=list(value['data'])
                while len(data)<(value.get('total') or 0):
                    page=get_json(path+('&' if '?' in path else '?')+f'offset={len(data)}&limit={len(value["data"])}')
                    if not page.get('data') or page.get('offset')!=len(data):raise Problem('Metabase分页未完成。',502)
                    data.extend(page['data'])
                return data
            raise Problem('Metabase列表响应格式无效。',502)
        def parse_time(value):
            if not isinstance(value,str) or not value.strip():return None
            try:
                return datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone.utc).timestamp()
            except (ValueError,OverflowError):return None
        def usage(last_used_at,last_viewed_at,recent_days,dashboard_events=None):
            now=time.time();cutoff=now-recent_days*86400
            card_ts=parse_time(last_used_at)
            evidence=[]
            if card_ts is not None:evidence.append({'kind':'card_last_used_at','value':last_used_at,'recent':card_ts>=cutoff})
            if dashboard_events is None:
                dashboard_events=[{'last_viewed_at':last_viewed_at}]
            for event in dashboard_events:
                value=event.get('last_viewed_at')
                timestamp=parse_time(value)
                evidence.append({'kind':'dashboard_last_viewed_at','value':value,
                    'recent':timestamp>=cutoff if timestamp is not None else None,
                    **({'dashboard_id':event['dashboard_id']} if event.get('dashboard_id') is not None else {}),
                    **({'dashboard_name':event['dashboard_name']} if event.get('dashboard_name') else {})})
            recent=any(e['recent'] is True for e in evidence)
            has_timestamp=any(parse_time(e.get('value')) is not None for e in evidence)
            return {'recent_usage':True if recent else False if has_timestamp else None,'recent_days':recent_days,
                'evidence':evidence,'last_used_at':last_used_at,'last_viewed_at':last_viewed_at,
                'usage_known':has_timestamp}
        cache={}
        def metadata(kind,key):
            if type(key) is not int or key<=0:raise Problem('Metabase元数据引用ID无效。',502)
            pair=(kind,key)
            if pair not in cache:
                if len(cache)>=(4000 if config.get('dashboard_discovery') else 150):raise Problem('Metabase依赖元数据超过采集上限，未截断采集。',413)
                value=get(kind+'/'+str(key))
                if value.get('id')!=key:raise Problem('Metabase元数据身份不一致。',502)
                cache[pair]=value
            return cache[pair]
        def resolve_mbql(query):
            tables=set();fields={};unsupported=[];source_cards={}
            def table(key):
                value=metadata('table',key);schema=value.get('schema');name=value.get('name')
                if not isinstance(schema,str) or not isinstance(name,str):
                    unsupported.append('table_without_schema');return None
                full=schema+'.'+name
                if not TABLE.fullmatch(full):unsupported.append('table_outside_warehouse_scope')
                tables.add(full);return full
            def walk(value,depth=0,seen_cards=frozenset()):
                if depth>25:raise Problem('Metabase查询嵌套过深。',413)
                if isinstance(value,dict):
                    source=value.get('source-table')
                    parent_id=value.get('source-card')
                    if type(parent_id) is int and parent_id>0:
                        source='card__'+str(parent_id)
                    if type(source) is int:table(source)
                    elif isinstance(source,str) and re.fullmatch(r'card__[1-9][0-9]*',source):
                        key=int(source[6:])
                        if key in seen_cards:raise Problem('Metabase卡片依赖存在循环。',502)
                        parent=discovered_cards.get(key) or metadata('card',key)
                        definition=parent.get('dataset_query',{})
                        source_cards[key]={'id':key,'name':parent.get('name'),'updated_at':parent.get('updated_at'),
                            'sha256':hashlib.sha256(encoded(definition).encode()).hexdigest(),'dataset_query':definition}
                        nested=normalize_dataset_query(definition)
                        if nested.get('type')=='native':
                            lineage=sql_lineage(nested.get('native',{}).get('query',''));tables.update(lineage['tables'])
                            if lineage['status'] not in {'static_parsed','static_template_parsed'}:unsupported.append('nested_native_sql')
                        else:walk(nested,depth+1,seen_cards|{key})
                    elif source is not None:unsupported.append('unresolved_source_table')
                    if value.get('lib/type')=='mbql.stage/native':
                        native=value.get('native');query=native if isinstance(native,str) else native.get('query','') if isinstance(native,dict) else ''
                        parsed=sql_lineage(query);tables.update(parsed['tables'])
                        if parsed['status']!='static_parsed':unsupported.append('native_stage_sql')
                    for item in value.values():walk(item,depth+1,seen_cards)
                elif isinstance(value,list):
                    fid=value[1] if len(value)>=2 and type(value[1]) is int else value[2] if len(value)>=3 and type(value[2]) is int else None
                    if value and value[0]=='field' and fid is not None:
                        f=metadata('field',fid);full=table(f.get('table_id'))
                        fields[fid]={'field_id':fid,'table':full,'field':f.get('name')}
                    for item in value:
                        if isinstance(item,(dict,list)):walk(item,depth+1,seen_cards)
            walk(query)
            return {'status':'mbql_partial' if unsupported or not tables else 'mbql_resolved','tables':sorted(tables),
                'fields':sorted(fields.values(),key=lambda f:f['field_id']),'source_cards':list(source_cards.values()),'unsupported':sorted(set(unsupported)),
                'requires_dwd_dws_modeling':any(t.split('.')[0].startswith('ods_') for t in tables) if tables else None,
                'executed':False,'approved':False}
        dashboard_cards={}
        discovery_dashboards={}
        discovered_cards={}
        membership_denied=[]
        owned_cards={}
        if config.get('dashboard_discovery'):
            # Detail GETs publish dashboard-read events in Metabase. Use the
            # directory and membership endpoints so this job cannot refresh its own usage.
            from concurrent.futures import ThreadPoolExecutor
            discovery_dashboards={d['id']:dict(d,dashcards=[]) for d in get_many('dashboard')
                                  if config['include_archived'] or not d.get('archived')}
            discovered_cards={c['id']:c for c in get_many('card?f=all')}
            with ThreadPoolExecutor(max_workers=4) as pool:
                dashboard_ids=list(discovery_dashboards)
                for did,owned in zip(dashboard_ids,pool.map(lambda d:get_many(f'dashboard/{d}/items'),dashboard_ids)):
                    for card in owned:
                        key=card['id']
                        owned_cards.setdefault(key,set()).add(did)
                        if key not in discovered_cards:
                            discovered_cards[key]=get(f'card/{key}')
                card_ids=list(discovered_cards)
                def membership(key):
                    try:return get_many(f'card/{key}/dashboards')
                    except AccessDenied:return None
                for cid, memberships in zip(card_ids,pool.map(membership,card_ids)):
                    if memberships is None:membership_denied.append(cid)
                    placed=owned_cards.get(cid,set()) | {d['id'] for d in (memberships or [])}
                    for did in sorted(placed & discovery_dashboards.keys()):
                        dashboard=discovery_dashboards[did]
                        dashboard['dashcards'].append({'card_id':cid})
                        dashboard_cards.setdefault(cid,[]).append({'dashboard_id':did,'dashboard_name':dashboard.get('name')})
            add('discovery-coverage.json',{'kind':'discovery_coverage','dashboards':len(discovery_dashboards),
                'directory_cards':len(discovered_cards),'membership_denied':membership_denied,
                'placed_cards':len(dashboard_cards)})
            config['dashboard_ids']=sorted(set(config['dashboard_ids'])|set(discovery_dashboards))
            config['card_ids']=sorted(set(config['card_ids'])|set(dashboard_cards))
        for key in config['card_ids']:
            card=discovered_cards.get(key) or get('card/'+str(key))
            if card.get('id')!=key:raise Problem('Metabase卡片身份不匹配。',502)
            query=card.get('dataset_query',{})
            normalized=normalize_dataset_query(query)
            value={field:card.get(field) for field in ['name','description','collection_id','database_id','display','visualization_settings','parameters']}
            refs=dashboard_cards.get(key,[])
            dashboard_events=[{'dashboard_id':r['dashboard_id'],'dashboard_name':r.get('dashboard_name'),
                'last_viewed_at':discovery_dashboards.get(r['dashboard_id'],{}).get('last_viewed_at')} for r in refs]
            last_viewed=max((event.get('last_viewed_at') for event in dashboard_events),
                key=lambda v:parse_time(v) or 0,default=None)
            try:
                lineage=(sql_lineage(normalized.get('native',{}).get('query','')) if normalized.get('type')=='native'
                         else resolve_mbql(normalized))
            except AccessDenied:
                lineage={'status':'metadata_access_denied','tables':[],'requires_dwd_dws_modeling':None,'executed':False,'approved':False}
            value.update(kind='card',external_id=key,origin=config['base_url']+'/question/'+str(key),dataset_query=query,normalized_query=normalized,
                lineage=lineage,
                usage=usage(card.get('last_used_at'),last_viewed,config.get('recent_days',90),dashboard_events),
                dashboard_refs=refs)
            value['usage']['dashboard_ids']=sorted({ref['dashboard_id'] for ref in refs})
            add('card-'+str(key)+'.json',value,card.get('updated_at'))
        for key in config['dashboard_ids']:
            dashboard=discovery_dashboards.get(key) or get('dashboard/'+str(key))
            if dashboard.get('id')!=key:raise Problem('Metabase看板身份不匹配。',502)
            add('dashboard-'+str(key)+'.json',{'kind':'dashboard','external_id':key,
                **{field:dashboard.get(field) for field in ['name','description','collection_id','parameters']},
                'usage':usage(None,dashboard.get('last_viewed_at'),config.get('recent_days',90),[
                    {'dashboard_id':key,'dashboard_name':dashboard.get('name'),
                     'last_viewed_at':dashboard.get('last_viewed_at')}]),
                'cards':[{'card_id':x.get('card_id'),'row':x.get('row'),'col':x.get('col'),'parameter_mappings':x.get('parameter_mappings',[])} for x in dashboard.get('dashcards',[])]},dashboard.get('updated_at'))
        for key in config['database_ids']:
            metadata=get('database/'+str(key)+'/metadata')
            tables=[{'id':t.get('id'),'schema':t.get('schema'),'name':t.get('name'),'fields':[
                {field:f.get(field) for field in ['id','name','display_name','base_type','semantic_type','description','fk_target_field_id']} for f in t.get('fields',[])]}
                for t in metadata.get('tables',[]) if TABLE.fullmatch(str(t.get('schema'))+'.'+str(t.get('name'))) and str(t.get('schema'))+'.'+str(t.get('name'))!=EXCLUDED]
            add('database-'+str(key)+'.json',{'kind':'database_metadata','external_id':key,'tables':tables,
                'scope':'Metabase缓存元数据；不代表线上表或数据已核验'})
    return items
