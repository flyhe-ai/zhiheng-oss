"""Validate the pinned NVIDIA interchange format, without generating definitions."""
import hashlib
import json
from pydantic import ValidationError
from knowledge_platform.backend.kgsp.vendor.auto_ontology.schemas import AutoOntologyModelDocument

UPSTREAM_COMMIT='fc43a82600e18b19d159c52023f54f5572f537ac'


def encoded(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def validate(document):
    raw=encoded(document)
    if len(raw.encode())>2_000_000:raise ValueError('模型文档不能超过 2MB')
    # extra=forbid recursively enforces the unmodified upstream Pydantic DTO.
    parsed=AutoOntologyModelDocument.model_validate(document,strict=True,extra='forbid')
    data=parsed.model_dump()
    seen=set();tables=set();columns=set();terms=set();attrs=set()
    def add(item,group):
        key=item['id']
        if not key or len(key)>2000 or key in seen:raise ValueError('重复或无效模型标识')
        seen.add(key);group.add(key)
    for db in data['data_layer']['databases']:
        add(db,set())
        for schema in db['schemas']:
            add(schema,set())
            for table in schema['tables']:
                add(table,tables)
                for column in table['columns']:add(column,columns)
    candidates=[]
    for i,term in enumerate(data['semantic_layer']['terms']):
        add(term,terms)
        if not set(term['represents'])<=tables:raise ValueError('术语 represents 必须引用文档中的数据表')
        candidates.append(('term',term['id'],term,f'semantic_layer.terms[{i}]'))
        for j,attr in enumerate(term['columns_attributes']):
            add(attr,attrs)
            if attr['column_id'] not in columns:raise ValueError('属性引用字段不存在')
            candidates.append(('column_attribute',attr['id'],attr,f'semantic_layer.terms[{i}].columns_attributes[{j}]'))
    for group,items in data['semantic_layer']['sql_attributes'].items():
        for i,attr in enumerate(items):
            add(attr,set())
            if attr['term_id'] not in terms or not set(attr['sql_column_is'])<=columns:raise ValueError('SQL 属性端点不存在')
            candidates.append(('sql_attribute',attr['id'],attr,f'semantic_layer.sql_attributes.{group}[{i}]'))
    for section in ['foreign_keys','joins']:
        for i,edge in enumerate(data['data_layer'][section]):
            if section=='foreign_keys':
                if edge['source_column_id'] not in columns or edge['target_column_id'] not in columns:raise ValueError('外键端点不存在')
            elif edge['source_table_id'] not in tables or edge['target_table_id'] not in tables:raise ValueError('关联表端点不存在')
            key=hashlib.sha256(encoded(edge).encode()).hexdigest()
            candidates.append((section,key,edge,f'data_layer.{section}[{i}]'))
    for i,edge in enumerate(data['semantic_layer']['semantic_fks']):
        if edge['column_attribute_id'] not in attrs or edge['column_id'] not in columns:raise ValueError('语义关联端点不存在')
        candidates.append(('semantic_fk',hashlib.sha256(encoded(edge).encode()).hexdigest(),edge,f'semantic_layer.semantic_fks[{i}]'))
    for i,analysis in enumerate(data['semantic_layer']['custom_analyses']):
        add(analysis,set())
        if not set(analysis['sql_column_is'])<=columns:raise ValueError('分析引用字段不存在')
        candidates.append(('custom_analysis',analysis['id'],analysis,f'semantic_layer.custom_analyses[{i}]'))
    if len(candidates)>5000:raise ValueError('单次导入候选不得超过 5000 项')
    if len({(kind,key) for kind,key,_,_ in candidates})!=len(candidates):raise ValueError('候选关系重复')
    return raw,candidates
