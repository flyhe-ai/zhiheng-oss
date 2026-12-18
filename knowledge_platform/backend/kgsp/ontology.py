"""Evidence-backed type model, distinct from metrics and warehouse instances."""
import hashlib
import json
from pathlib import Path
import yaml
from .yaml_source import read_yaml
from .kb.service import Problem

MODEL = 'knowledge_platform/ontology/ecommerce.yaml'


def read_model(root, *, allowed_sources=None):
    root = Path(root).resolve()
    try:
        manifest_file = root / MODEL
        if allowed_sources is not None and (manifest_file.resolve()!=manifest_file or manifest_file.stat().st_size>2_000_000):
            raise ValueError('Unexpected governed ontology manifest')
        raw = manifest_file.read_bytes()
        model = read_yaml(raw)
        if allowed_sources is not None and {k:v['path'] for k,v in model['sources'].items()}!=allowed_sources:
            raise ValueError('Unexpected governed ontology source mapping')
        manifest = {MODEL: hashlib.sha256(raw).hexdigest()}
        evidence = {}
        loaded = {}
        for key, ref in model['sources'].items():
            path = (root / ref['path']).resolve()
            if not path.is_relative_to(root) or (allowed_sources is not None and path!=root/ref['path']):
                raise ValueError('Source outside project')
            data = path.read_bytes()
            if len(data) > 2_000_000:
                raise ValueError('Source too large')
            manifest[ref['path']] = hashlib.sha256(data).hexdigest()
            loaded[key] = data.decode('utf-8')
            evidence[key] = dict(ref, sha256=manifest[ref['path']], excerpt=loaded[key][:2200])
        entities_doc = read_yaml(loaded['entities'])
        concepts_doc = read_yaml(loaded['concepts'])
        dimensions_doc = read_yaml(loaded['dimensions'])
        scenario_doc = read_yaml(loaded['scenario'])
        entities = {e['name']:e for e in entities_doc['entities']}
        concepts = {x['name']:x for x in concepts_doc['concepts']}
        dimensions = {x['name']:x for x in dimensions_doc['dimensions']}
        scenario_metrics = {x['name']:x for x in scenario_doc['metrics']}
        relations = {r['name']:r for r in read_yaml(loaded['relations'])['relations']}
        for group in ['types', 'relations', 'actions']:
            for item in model[group]:
                item['evidence'] = [dict(evidence[k]) for k in item.pop('sources')]
                item['evidence'].append({'path':MODEL, 'locator':group+'.'+item['id'], 'sha256':manifest[MODEL], 'excerpt':yaml.safe_dump({k:v for k,v in item.items() if k!='evidence'}, allow_unicode=True, sort_keys=False)})
                item['status'] = 'pending'
        for item in model['types']:
            item['physical'] = None
            if item.get('entity'):
                entity = entities[item['entity']]
                item['physical'] = {**entity['physical_preferred'], 'primary_key':entity['primary_key'], 'grain':entity['grain']}
                props = [{'id':'physical:'+a['name'], 'label':a['label'], 'field':a['field'], 'kind':'数仓字段', 'mapping_status':'source_declared'} for a in entity.get('attributes',[])]
                keys = [{'id':'key:'+key, 'label':key+'（标识）', 'field':field, 'kind':'数仓标识字段', 'mapping_status':'source_declared'} for key, field in entity.get('keys',{}).items()]
                item['properties'] = keys + props + item['properties']
                for ev in item['evidence']:
                    if ev['path'] == evidence['entities']['path']:
                        ev.update(locator='entities.'+entity['name'], excerpt=yaml.safe_dump(entity, allow_unicode=True, sort_keys=False))
        for relation in model['relations']:
            relation['physical_relation'] = None
            if relation.get('semantic_relation'):
                declaration = relations[relation['semantic_relation']]
                relation['physical_relation'] = declaration
                for ev in relation['evidence']:
                    if ev['path'] == evidence['relations']['path']:
                        ev.update(locator='relations.'+declaration['name'], excerpt=yaml.safe_dump(declaration, allow_unicode=True, sort_keys=False))
        ids = {t['id'] for t in model['types']}
        if len(ids) != len(model['types']):
            raise ValueError('Duplicate type')
        for relation in model['relations']:
            if relation['source'] not in ids or relation['target'] not in ids:
                raise ValueError('Unknown relation endpoint')
        for action in model['actions']:
            if not set(action['subjects']) <= ids:
                raise ValueError('Unknown action subject')
            if action['availability'] == 'available' and (action['effect'] != 'navigate_only' or action.get('target_metric') not in {'ec_valid_order_cnt','ec_refund_amount'}):
                raise ValueError('Unsupported action capability')
        from .ontology_detail import expand_catalog
        detail = expand_catalog(model, loaded, evidence)
        model.pop('sources')
        return {**model, **detail,
                'source_manifest':manifest, 'content_hash':hashlib.sha256(json.dumps({'sources':manifest,'projection':'ontology-v3'},sort_keys=True).encode()).hexdigest(),
                'origin':'local_evidence', 'instances':[], 'instance_status':'not_connected',
                'integration':{'openspg':'not_connected','auto_ontology':'not_connected'},
                'notice':'依据本地业务文档与共享语义整理的参考类型模型；关系待逐项确认。对象与建模展示实体、业务规则、跨系统业务身份及其属性关系；指标和分析维度归入知识与指标入口，并通过语义 ID 关联业务对象。未实时读取 SPG，未导入业务实例。物理字段只作为映射证据。'}
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        raise Problem('本体来源缺失、不可读或引用无效，请核查模型与证据文件。', 409) from None
