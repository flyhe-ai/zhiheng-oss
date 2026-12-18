"""Project explicit semantic declarations without inferring undeclared joins or capabilities."""
from collections import Counter
import re
import yaml
from .yaml_source import read_yaml


def expand_catalog(model, loaded, evidence):
    def ev(key, locator, payload):
        return [dict(evidence[key], locator=locator, excerpt=payload if isinstance(payload, str) else yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))]

    def ec(key, section):
        records = read_yaml(loaded[key])[section]
        result = {x['name']:x for x in records if x.get('warehouse')=='ec'}
        if len(result) != sum(x.get('warehouse')=='ec' for x in records):
            raise ValueError('Duplicate semantic ID')
        return result

    entities, concepts, dimensions = ec('entities','entities'), ec('concepts','concepts'), ec('dimensions','dimensions')
    metrics = ec('scenario','metrics')
    enums = read_yaml(loaded['glossary'])['enums']
    catalog, links = [], []
    for key, records, kind in [('entities',entities,'entity'),('concepts',concepts,'concept'),('dimensions',dimensions,'dimension'),('scenario',metrics,'metric')]:
        for name, record in records.items():
            physical = record.get('physical_preferred') or record.get('physical_mapping')
            properties = {}
            if kind=='entity':
                for field_name, field in record.get('keys',{}).items():
                    properties[field] = {'id':field,'field':field,'label':field_name,'roles':['标识字段'],'data_type':None,'nullable':None,'unit':None,
                        'table':physical['table'], 'evidence':ev(key,f'entities.{name}.keys.{field_name}',{field_name:field})}
                for attr in record.get('attributes',[]):
                    field = attr['field']
                    prop = properties.setdefault(field, {'id':field,'field':field,'roles':[],'data_type':None,'nullable':None,'unit':None,'table':physical['table'],'evidence':[]})
                    prop['label']=attr['label']
                    prop['roles'].append('业务属性')
                    prop['evidence'] += ev(key,f'entities.{name}.attributes.{attr["name"]}',attr)
            catalog.append({'id':name,'label':record.get('label',name),'asset_type':kind,'entity':name if kind=='entity' else record.get('entity'),
                'domain':record.get('data_domain') or record.get('source_data_domain') or 'trade',
                'physical':physical,'definition':record,'properties':list(properties.values()),'status':'source_declared',
                'evidence':ev(key,f'{key}.{name}',record)})
    by_id = {x['id']:x for x in catalog}
    if len(by_id)!=len(catalog):
        raise ValueError('Cross-kind semantic ID collision')
    for binding in model.get('property_enums',[]):
        asset = by_id[binding['entity']]
        prop = next((x for x in asset['properties'] if x['field']==binding['field']), None)
        if prop is None:
            raise ValueError('Unknown enum field binding')
        dictionary = enums[binding['enum']]
        prop['enum_values'] = [{'value':str(k),'label':str(v)} for k,v in dictionary.items()]
        prop['enum_status'] = '词汇表登记值，未核查线上字典最新版本'
        prop['evidence'] += ev('glossary','enums.'+binding['enum'],dictionary)

    def link(source,target,kind,label,key,payload,link_id=None,**extras):
        if source not in by_id or target not in by_id:
            raise ValueError('Unresolved semantic reference')
        links.append({'id':link_id or f'{kind}:{source}:{target}','source':source,'target':target,'kind':kind,'label':label,
            'status':'source_declared','evidence':ev(key, f'{key}.{link_id or source}',payload),**extras})

    all_entities = {x['name'] for x in read_yaml(loaded['entities'])['entities']}
    for relation in read_yaml(loaded['relations'])['relations']:
        if relation['from'] not in all_entities or relation['to'] not in all_entities:
            raise ValueError('Unresolved entity relation')
        # Exclude cross-domain relations rather than exposing the other domain.
        if relation['from'] not in entities or relation['to'] not in entities:
            continue
        link(relation['from'],relation['to'],'entity_relation',relation['label'],'relations',relation,relation['name'],
            join=relation['join'],cardinality=relation['type'],
            constraint='来源声明的关联，尚未核验租户范围、快照时点、空值匹配及关联前后行数/金额守恒；不是可直接执行的 JOIN。')
    for name, record in concepts.items():
        link(name,record['entity'],'concept_applies_to','规则适用于','concepts',record)
    for name, record in dimensions.items():
        link(name,record['entity'],'dimension_of','分析维度属于','dimensions',record)
    for name, record in metrics.items():
        link(name,record['entity'],'metric_measures','度量对象','scenario',record)
        for condition in record.get('filters',[]):
            if condition.get('concept'):
                link(name,condition['concept'],'metric_uses_concept','使用过滤规则','scenario',condition)
    # Only explicit model roles and documented distinctions; no physical keys inferred.
    for core in model['types']:
        if core.get('entity'):
            by_id[core['entity']]['business_definition']=core['definition']
            by_id[core['entity']]['identity']=core['identity']
            by_id[core['entity']]['mapping_note']=core['mapping_note']
            by_id[core['entity']]['evidence']+=core['evidence']
        else:
            asset={'id':core['id'],'label':core['label'],'asset_type':'business','entity':None,'domain':'trade','physical':None,
                'definition':{'description':core['definition'],'identity':core['identity'],'mapping_note':core['mapping_note']},
                'properties':[], 'contract_properties':core['properties'],'status':'pending','evidence':core['evidence']}
            catalog.append(asset);by_id[asset['id']]=asset
    core_ids={x['id']:x.get('entity',x['id']) for x in model['types']}
    for relation in model['relations']:
        if relation.get('semantic_relation'):
            continue
        links.append({**relation,'id':'business:'+relation['id'],'source':core_ids[relation['source']],'target':core_ids[relation['target']], 'kind':'business_relation'})
    def term_excerpt(term):
        match = re.search(r'\*\*'+re.escape(term)+r'\*\*:(.*?)(?=\n\*\*|\Z)',loaded['domain'],re.S)
        if not match:
            raise ValueError('Missing business term evidence')
        return '**'+term+'**:'+match.group(1)
    for role in model.get('order_roles',[]):
        asset={'id':role['id'],'label':role['label'],'asset_type':'business','domain':'trade','entity':None,'physical':None,'properties':[],
            'status':'reference','definition':{'description':role['description'],'identity':'系统内订单身份待映射；不能继承通用订单表的归一主键','mapping_note':'来源有业务定义，未登记单独物理表、JOIN 键或执行能力'},
            'evidence':ev('domain',role['term'],term_excerpt(role['term']))}
        catalog.append(asset);by_id[asset['id']]=asset
        # Context association, not subclassOf: supply-chain and supplier orders are not 示例渠道 orders.
        link('ec_order',asset['id'],'business_role','相关订单角色','domain',term_excerpt(role['term']))
    for relation in model.get('role_relations',[]):
        link(relation['source'],relation['target'],'business_relation',relation['label'],'domain',term_excerpt(relation['term']),relation['id'],
            cardinality='待核验',join=None,constraint='文档参考关系，未登记物理关联键；不得用同名订单号自动合并系统身份。')
    # Expose execution capabilities only for the three existing public metric IDs.
    for item in catalog:
        item['query_metric'] = item['id'] if item['id'] in {'ec_gmv','ec_valid_order_cnt'} else None
        item['action_ids']=[a['id'] for a in model['actions'] if any(core_ids.get(subject)==item['id'] for subject in a['subjects'])]
    if len({x['id'] for x in catalog})!=len(catalog) or len({x['id'] for x in links})!=len(links):
        raise ValueError('Duplicate projected asset or relationship')
    return {'fine_catalog':catalog,'fine_relations':links,'fine_counts':dict(Counter(x['asset_type'] for x in catalog)),
        'parsing':{'mode':'显式声明解析 + 文档参考模型',
          'steps':['读取本地 YAML 中的实体、概念、维度、指标及明确关联','按语义 ID 连接引用，保留物理粒度、关联键和原文证据','按明确字段绑定加载枚举；业务文档细分订单角色','按选中对象展示局部关系；来源变更更新版本摘要'],
          'limits':['未运行 GPT 或 Auto Ontology 文档抽取','未扫描实时数仓字段全量，类型/单位/可空性未登记则显示未知','required_dimensions 是场景级清单，不推导所有指标都可按全部维度查询','来源声明不等于已审批关系、已验证 JOIN 或真实业务实例']}}
