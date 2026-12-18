"""Ontology types and SQL parsing for read-only use."""
import hashlib,json,re,yaml,sqlglot
from sqlglot import exp
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
TYPE_LABELS = {'Warehouse': '数仓', 'Table': '数据表', 'Column': '字段', 'Metric': '指标',
    'Entity': '业务对象', 'Attribute': '业务属性', 'Dimension': '分析维度', 'Concept': '业务概念',
    'JoinRule': '关联规则', 'ReviewItem': '确认记录', 'SourceDocument': '来源文档'}
COMMON = {'description', 'sourcePath', 'sourceLocator', 'sourceHash', 'sourceVersion', 'importStatus'}
PROPS = {
    'Warehouse': {'warehouse'},
    'Table': {'warehouse', 'database', 'tableName', 'layer', 'ddlStatus', 'onlineStatus'},
    'Column': {'warehouse', 'tableName', 'fieldName', 'dataType', 'columnComment', 'partition', 'definitionStatus'},
    'Metric': {'warehouse', 'scenario', 'metricName', 'definitionJson', 'aggregation', 'measure', 'grain',
               'filtersJson', 'timeSemanticsJson', 'definitionReview', 'reviewLevel', 'mappingStatus', 'glossaryJson'},
    'Entity': {'warehouse', 'entityName', 'grain', 'primaryKey', 'definitionJson', 'reviewLevel'},
    'Attribute': {'warehouse', 'attributeName', 'datatype', 'definitionJson', 'reviewLevel'},
    'Dimension': {'warehouse', 'dimensionName', 'definitionJson', 'mappingStatus', 'reviewLevel'},
    'Concept': {'conceptName', 'definitionJson', 'reviewLevel'},
    'JoinRule': {'joinName', 'cardinality', 'joinJson', 'definitionJson', 'reviewLevel'},
    'ReviewItem': {'scenario', 'state', 'confirmationItem', 'recordJson'},
    'SourceDocument': {'sha256', 'fileKind'},
}
RELATIONS = {
    ('Warehouse', 'hasTable', 'Table'): '包含表', ('Table', 'hasColumn', 'Column'): '包含字段',
    ('Metric', 'mapsToTable', 'Table'): '登记来源表', ('Metric', 'mapsToColumn', 'Column'): '登记映射字段',
    ('Metric', 'aboutEntity', 'Entity'): '度量对象', ('Metric', 'numerator', 'Metric'): '分子指标',
    ('Metric', 'denominator', 'Metric'): '分母指标', ('Metric', 'filteredBy', 'Concept'): '过滤概念',
    ('Metric', 'hasDefinitionReview', 'ReviewItem'): '指标口径确认记录',
    ('Entity', 'mapsToTable', 'Table'): '映射表', ('Entity', 'hasAttribute', 'Attribute'): '具有属性',
    ('Attribute', 'mapsToColumn', 'Column'): '映射物理字段', ('Dimension', 'mapsToColumn', 'Column'): '映射字段',
    ('Dimension', 'aboutEntity', 'Entity'): '所属对象', ('Concept', 'aboutEntity', 'Entity'): '约束对象',
    ('JoinRule', 'fromEntity', 'Entity'): '起点对象', ('JoinRule', 'toEntity', 'Entity'): '终点对象',
}
for _kind in TYPE_LABELS:
    if _kind != 'SourceDocument':
        RELATIONS[(_kind, 'evidencedBy', 'SourceDocument')] = '来源依据'


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def glossary_metric(glossary, reference):
    # Only a named metric is eligible; never fall back to the whole glossary.
    prefix = 'glossary.metrics.'
    if not reference.startswith(prefix) or not reference[len(prefix):]:
        raise ValueError('Expected a named glossary.metrics reference')
    return glossary.get('metrics', {}).get(reference[len(prefix):], {})


def parse_ddl(text):
    """Only explicit CREATE TABLE column definitions; no SELECT alias inference or CTAS."""
    tokens = sqlglot.tokenize(text, read='hive')
    result, skipped = [], []
    for i, token in enumerate(tokens):
        if token.text.upper() != 'CREATE' or token.token_type.name != 'CREATE':
            continue
        end = next((t.end + 1 for t in tokens[i:] if t.token_type.name == 'SEMICOLON'), len(text))
        statement = text[token.start:end]
        # Explicitly exclude CTAS and temporary schemas before the parser fallback.
        match = re.match(r'CREATE\s+(?:EXTERNAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\w.]+)\s*\(', statement, re.I)
        if not match:
            skipped.append({'line': token.line, 'reason': 'not_explicit_table_ddl'})
            continue
        tree = sqlglot.parse_one(statement, read='hive', error_level='RAISE')
        if not isinstance(tree, exp.Create) or not isinstance(tree.this, exp.Schema) or not isinstance(tree.this.this, exp.Table):
            raise ValueError('Unsupported explicit CREATE TABLE structure')
        table = tree.this.this
        if table.db not in {'dim_ec', 'dwd_ec', 'dws_ec', 'ads_ec'}:
            skipped.append({'line': token.line, 'reason': 'outside_named_warehouse_schemas'})
            continue
        columns = []
        partitions = set()
        for part in tree.find_all(exp.PartitionedByProperty):
            partitions.update(c.name.lower() for c in part.find_all(exp.ColumnDef))
        for column in tree.find_all(exp.ColumnDef):
            comment = next(column.find_all(exp.CommentColumnConstraint), None)
            columns.append({'name': column.name.lower(), 'type': column.kind.sql(dialect='hive'),
                'comment': comment.this.this if comment else '', 'partition': column.name.lower() in partitions})
        names = [c['name'] for c in columns]
        if len(names) != len(set(names)):
            raise ValueError(f'Duplicate DDL field: {table.sql()}')
        comment = next(tree.find_all(exp.SchemaCommentProperty), None)
        result.append({'table': f'{table.db}.{table.name}'.lower(), 'line': token.line, 'columns': columns,
                       'comment': comment.this.this if comment else ''})
    return result, skipped


