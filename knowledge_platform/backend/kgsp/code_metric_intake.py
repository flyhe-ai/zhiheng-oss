"""Read metric contracts and cite their original SQL without granting query access."""
from functools import lru_cache
from pathlib import Path
import hashlib
import os
import re
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
import yaml
from .yaml_source import read_yaml

from .ecommerce import SOURCE_FILES
from .source_connectors import EXCLUDED
from .kb.service import Problem


def code_items(ec, actor):
    catalog = ec.catalog(actor)
    sql_root = Path(os.environ.get('ZHOSS_SQL_PROJECT', Path(__file__).resolve().parents[3]/'examples/demo/sql')).resolve()

    @lru_cache(maxsize=None)
    def document(path):
        data = path.read_bytes()
        return read_yaml(data), hashlib.sha256(data).hexdigest()

    @lru_cache(maxsize=None)
    def sql_reference(raw_path):
        path = (sql_root / raw_path).resolve()
        if not path.is_relative_to(sql_root) or path.suffix.lower() != '.sql' or not path.is_file():
            return {'kind':'warehouse_sql', 'path':str(raw_path), 'status':'unavailable'}
        return {'kind':'warehouse_sql', 'path':str(path), 'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}

    def entry(key, metric_id, name, description, evidence, lineage):
        lineage.setdefault('execution_scope', 'governance_only')
        lineage['excluded_source'] = EXCLUDED in lineage.get('tables', [])
        lineage['requires_dwd_dws_modeling'] = any(t.startswith('ods_') for t in lineage.get('tables', []))
        return {'id':key, 'metric_id':metric_id, 'name':name, 'definition':description, 'origin':'code_metric',
                'usage':{'source':'code_catalog'}, 'lineage':lineage, 'source_revision':evidence[0]['sha256'],
                'evidence':evidence, 'source_id':None, 'source_object_id':None}

    items = []
    catalog_by_id = {m['id']:m for m in catalog['items']}
    glossary_path = ec.root / SOURCE_FILES['glossary']
    glossary_doc, glossary_hash = document(glossary_path)
    glossary = glossary_doc['metrics']
    concepts_doc, concepts_hash = document(ec.root / SOURCE_FILES['concepts'])
    shared = {c['name']:c['condition'] for c in concepts_doc['concepts'] if 'condition' in c}
    referenced = set()
    for path in sorted((ec.root/'semantic_layer/scenarios').glob('*/semantic.yaml')):
        scenario, version = document(path)
        concepts = shared | {c['name']:c.get('condition',c['name']) for c in scenario.get('concepts',[])}
        for metric in scenario.get('metrics',[]):
            key = metric['name']
            label = metric['label']
            term = metric.get('source_ref','').removeprefix('glossary.metrics.')
            referenced.add(term)
            meaning = glossary.get(term, {})
            ev = [{'kind':'scenario_definition','path':str(path.relative_to(ec.root)),'locator':key,'sha256':version}]
            if meaning:
                ev.append({'kind':'glossary','path':SOURCE_FILES['glossary'],'locator':term,'sha256':glossary_hash})
            verification = metric.get('verification',{})
            if verification.get('source_sql'):
                ev.append(sql_reference(verification['source_sql']))
            filters = []
            for rule in metric.get('filters',[]):
                name = rule.get('concept')
                filters.append(concepts.get(name,name) if name else rule.get('condition'))
                if name in shared:
                    ev.append({'kind':'filter','path':SOURCE_FILES['concepts'],'locator':name,'sha256':concepts_hash})
            lineage = {'tables':[metric['physical_preferred']['table']], 'grain':metric.get('grain'),
                       'aggregation':metric.get('aggregation'),'measure':metric.get('measure'),'filters':filters,
                       'event_time':metric.get('time_semantics',{}).get('event_time'),
                       'formula':meaning.get('expression'), 'sql':verification.get('semantic_sql_template')}
            if key in catalog_by_id:
                official = catalog_by_id[key]
                lineage.update(execution_scope='existing_trial' if official['can_trial'] else 'governance_only',
                               unit=official.get('unit'), original_status=official['business_status'])
                ev.extend(e for e in official['evidence'] if e not in ev)
            items.append(entry(key,key,label,meaning.get('description') or label,ev,lineage))

    for m in catalog['items']:
        if not any(i['id']==m['id'] for i in items):
            lineage = {k:m.get(k) for k in ('aggregation','measure','event_time','filters','unit')}
            lineage.update(tables=[m['table']], original_status=m['business_status'])
            items.append(entry(m['id'],m['id'],m['label'],m['definition'],[*m['evidence'],sql_reference(m['source_sql'])],lineage))
    for name, m in glossary.items():
        if name not in referenced:
            ev = [{'kind':'glossary','path':SOURCE_FILES['glossary'],'locator':name,'sha256':glossary_hash}]
            items.append(entry('glossary:'+name,None,name,m.get('description') or name,ev,
                               {'formula':m.get('expression'),'tables':[]}))
    path = sql_root/'governance/semantic_layer/metrics.yaml'
    if path.is_file():
        warehouse, version = document(path)
        for m in warehouse['metrics']:
            ev = [{'kind':'warehouse_definition','path':str(path),'locator':m['id'],'sha256':version}]
            tables = []
            for ref in m.get('evidence',[]):
                tables.append(ref['locator'])
                actual = sql_reference(ref['path'])
                ev.append(actual | {'locator':ref['locator'],'declared_sha256':ref.get('sha256'),
                                    'matches_definition':actual.get('sha256') == ref.get('sha256')})
            lineage = {'tables': tables, 'formula': m.get('formula_candidate'), 'event_time': m.get('time_attribute'),
                       'unit': m.get('unit'), 'original_status': m.get('review')}
            # Retain declared warehouse filters for review only. This never grants query access.
            if 'filters' in m:
                conditions = m['filters']
                if not isinstance(conditions, list) or not all(isinstance(c, str) and c.strip() for c in conditions):
                    raise Problem('数仓指标的筛选条件应为非空文本组成的列表。', 409)
                lineage['filters'] = conditions
            items.append(entry('warehouse:'+m['id'],m['id'],m['label'],m['description'],ev,lineage))
    sql_scan={'files':0,'excluded_files':0,'unparsed_files':[],'outputs':0}
    for layer in ('DWD_EC','DWS_EC','DIM_EC','ADS_EC'):
        for path in sorted((sql_root/layer).rglob('*.sql')):
            sql_scan['files']+=1
            if path.stem.casefold()==EXCLUDED.split('.')[-1]:
                sql_scan['excluded_files']+=1
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(sql_root):
                sql_scan['unparsed_files'].append(str(path.relative_to(sql_root)))
                continue
            try:
                trees=parse(path.read_text(encoding='utf-8-sig'),read='spark')
            except (SqlglotError,UnicodeError,RecursionError):
                sql_scan['unparsed_files'].append(str(path.relative_to(sql_root)))
                continue
            for pos,tree in enumerate(trees):
                if not isinstance(tree,exp.Insert) or tree.expression is None:continue
                dest=tree.this if isinstance(tree.this,exp.Table) else tree.this.find(exp.Table)
                if not dest:continue
                target='.'.join(x for x in (dest.db,dest.name) if x)
                query=tree.expression
                tables=sorted({t.db+'.'+t.name for t in query.find_all(exp.Table) if t.db})
                group=query.args.get('group')
                for idx,projection in enumerate(query.selects):
                    if not projection.find(exp.AggFunc):continue
                    column=projection.alias_or_name or 'output_'+str(idx+1)
                    definition=(projection.this if isinstance(projection,exp.Alias) else projection).sql(dialect='spark')
                    metric_id=target+'.'+column
                    stable=f'sql:{path.relative_to(sql_root)}:{pos}:{idx}'
                    evidence=sql_reference(str(path)) | {'locator':metric_id}
                    lineage={'tables':tables,'target_table':target,'formula':definition,'measure':column,
                             'grain':', '.join(x.sql(dialect='spark') for x in group.expressions) if group else None,
                             'source_variant':bool(re.search(r'_(test|copy|v[0-9]+)($|_)',path.stem))}
                    items.append(entry(stable,metric_id,column,'加工表 '+target+' 的聚合输出字段。',[evidence],lineage))
                    sql_scan['outputs']+=1
    if len({i['id'] for i in items}) != len(items):
        raise Problem('代码来源包含重复的指标标识，请核对场景文件。',409)
    return items, sql_scan
