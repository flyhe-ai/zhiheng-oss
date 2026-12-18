"""Read-only entity comparison for a single extraction batch."""
import hashlib
import os
import re
from functools import lru_cache
from pathlib import Path

import yaml
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from knowledge_platform.integrations.auto_ontology.adapter import validate
from .source_connectors import EXCLUDED
from .kb.service import Problem


def native_preview(document, source_name, source_revision):
    _, records = validate(document)
    return [
        {'id': key, 'kind': kind, 'semantic_id': key, 'payload': payload, 'state': 'preview',
         'evidence': {'source_name': source_name, 'source_revision': source_revision, 'locator': locator}}
        for kind, key, payload, locator in records
    ]


def entity_overview(entity, records, document=None):
    """Resolve by explicit IDs within this batch, never by similar names."""
    payload = entity['payload']
    key = entity['semantic_id']
    tables, columns, table_terms = {}, {}, {}
    if document is not None:
        for database in document.get('data_layer', {}).get('databases', []):
            for schema in database.get('schemas', []):
                for table in schema.get('tables', []):
                    name = table.get('name') or table['id']
                    if '.' not in name and schema.get('name'):
                        name = f"{schema['name']}.{name}"
                    fields = [dict(id=c['id'], table=table['id'], name=c.get('name') or c['id'],
                                   description=c.get('description', ''), type=c.get('type', ''))
                              for c in table.get('columns', [])]
                    tables[table['id']] = {'id': table['id'], 'name': name, 'description': table.get('description', ''),
                                           'pk': table.get('pk', []), 'fields': fields}
                    columns.update((field['id'], field) for field in fields)
        for record in records:
            if record['kind'] == 'term':
                for table_id in record['payload']['represents']:
                    table_terms.setdefault(table_id, []).append(record['payload']['name'])

    represented = set(payload.get('represents', []))
    attribute_ids = {a['id'] for a in payload.get('columns_attributes', [])}
    attribute_columns = {r['semantic_id']: r['payload']['column_id'] for r in records if r['kind'] == 'column_attribute'}
    entity_names = {r['semantic_id']: r['payload']['name'] for r in records if r['kind'] in ('doc_entity', 'doc_metric')}
    groups = {name: [] for name in ('properties', 'relations', 'lifecycle', 'rules', 'actions', 'metrics', 'dimensions', 'analysis')}
    doc_groups = {'doc_property': 'properties', 'doc_rule': 'rules', 'doc_action': 'actions',
                  'doc_metric': 'metrics', 'doc_dimension': 'dimensions', 'doc_lifecycle': 'lifecycle'}

    def table_endpoint(table_id):
        return {'label': ' / '.join(table_terms.get(table_id, [])), 'table': tables.get(table_id, {}).get('name', table_id)}

    def column_endpoint(column_id):
        field = columns[column_id]
        return {**table_endpoint(field['table']), 'field': field['name']}

    for record in records:
        kind, value = record['kind'], record['payload']
        if kind in doc_groups and value.get('subject_id') == key:
            groups[doc_groups[kind]].append(record)
        elif kind == 'column_attribute' and record['semantic_id'] in attribute_ids:
            groups['properties'].append({**record, 'field': columns.get(value['column_id'])})
        elif kind == 'sql_attribute' and value['term_id'] == key:
            groups['analysis'].append(record)
        elif kind == 'custom_analysis' and any(columns[c]['table'] in represented for c in value['sql_column_is']):
            groups['analysis'].append(record)
        elif kind == 'doc_relation' and key in (value.get('subject_id'), value.get('target_id')):
            source, target = value['subject_id'], value['target_id']
            groups['relations'].append({**record, 'source': {'label': entity_names.get(source, source)},
                                        'target': {'label': entity_names.get(target, target)}})
        elif kind == 'joins' and represented.intersection((value['source_table_id'], value['target_table_id'])):
            groups['relations'].append({**record, 'source': table_endpoint(value['source_table_id']),
                                        'target': table_endpoint(value['target_table_id']), 'condition': value['join_columns']})
        elif kind in ('foreign_keys', 'semantic_fk'):
            if kind == 'foreign_keys':
                source, target = value['source_column_id'], value['target_column_id']
                if not any(columns[c]['table'] in represented for c in (source, target)):
                    continue
            else:
                source, target = attribute_columns.get(value['column_attribute_id']), value['column_id']
                if source is None or not (value['column_attribute_id'] in attribute_ids or columns[target]['table'] in represented):
                    continue
            groups['relations'].append({**record, 'source': column_endpoint(source), 'target': column_endpoint(target)})

    physical = [tables[t] for t in payload.get('represents', []) if t in tables]
    for table in physical:
        table['pk'] = [columns[c]['name'] if c in columns else c for c in table['pk']]
    # Only use qualified, exact table identifiers to look up local code evidence.
    table_names = [table['name'] for table in physical]
    if entity['kind'] == 'doc_entity':
        table_names.append(payload['name'])
    context = code_context(table_names)
    return {'entity': entity, 'groups': groups, 'tables': physical, **context}


@lru_cache(maxsize=12)
def _load_yaml(path, mtime_ns, size):
    raw = path.read_bytes()
    return yaml.safe_load(raw), hashlib.sha256(raw).hexdigest()


def _catalog_file(root, name):
    path = (root / 'governance' / 'semantic_layer' / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Invalid local catalog path')
    info = path.stat()
    if info.st_size > 8_000_000:
        raise ValueError('Local catalog exceeds read limit')
    return _load_yaml(path, info.st_mtime_ns, info.st_size)


def code_context(table_names):
    result = {'code_assets': [], 'domain_relations': [], 'sql_lineage': []}
    scope = {name.casefold() for name in table_names if re.fullmatch(r'[\w]+\.[\w]+', name)}
    if not scope:
        return result
    root = Path(os.environ.get('ZHOSS_SQL_PROJECT', Path(__file__).resolve().parents[3]/'examples/demo/sql')).resolve()
    try:
        assets, _ = _catalog_file(root, 'data_assets.yaml')
        ontology, _ = _catalog_file(root, 'ontology.yaml')
        relations, version = _catalog_file(root, 'relations.yaml')
    except (OSError, ValueError, yaml.YAMLError):
        return result
    entities = {item['id']: item for item in ontology['entities']}
    matched = {key for key, item in entities.items() if item.get('physical_preferred') in scope}
    for relation in relations['relations']:
        source, target = relation['from'], relation['to']
        if relation.get('review') == 'technical_lineage' or not matched.intersection((source, target)):
            continue
        if source not in entities or target not in entities:
            continue
        def endpoint(key):
            item = entities[key]
            return {'label': item['label'], 'table': item.get('physical_preferred')}
        endpoints = endpoint(source), endpoint(target)
        result['domain_relations'].append({'id': relation['id'], 'name': relation['label'],
            'source': endpoints[0], 'target': endpoints[1], 'condition': relation.get('join'),
            'outside_query_scope': any(item['table'] == EXCLUDED for item in endpoints),
            'evidence': [{'path': 'governance/semantic_layer/relations.yaml', 'locator': relation['id'], 'sha256': version},
                         *relation.get('evidence', [])]})
    for asset in assets['assets']:
        if asset['id'] not in scope or asset['id'] == EXCLUDED:
            continue
        source = asset['source']
        record = {key: asset.get(key) for key in ('id', 'description', 'primary_key', 'fields', 'source')}
        result['code_assets'].append(record)
        for key in matched:
            item = entities[key]
            if item['physical_preferred'] == asset['id']:
                record.update(label=item['label'], grain=item.get('grain'))
                break
        try:
            path = (root / source['path']).resolve()
            if not path.is_relative_to(root) or path.suffix.lower() != '.sql' or path.stat().st_size > 2_000_000:
                continue
            text = path.read_bytes()
            checksum = hashlib.sha256(text).hexdigest()
            record['source_changed'] = checksum != source.get('sha256')
            result['sql_lineage'].extend(sql_lineage(text.decode(), asset['id'], source['path'], checksum))
        except (OSError, UnicodeError, SqlglotError):
            continue
    return result


def sql_lineage(text, table_name, path, checksum):
    def qualified(table):
        return '.'.join(p.name for p in table.parts)

    def source(expr):
        return {'alias': expr.alias_or_name, 'tables': list(dict.fromkeys(qualified(t) for t in expr.find_all(exp.Table)))}

    entries = []
    for statement in parse(text, read='spark'):
        if not isinstance(statement, exp.Insert):
            continue
        destination = statement.this.find(exp.Table)
        if destination is None or qualified(destination).casefold() != table_name:
            continue
        for select in statement.expression.find_all(exp.Select):
            from_clause = select.args.get('from_')
            if from_clause is None:
                continue
            aliases = [source(from_clause.this)]
            for join in select.args.get('joins', []):
                right = source(join.this)
                on, using = join.args.get('on'), join.args.get('using')
                referenced = {col.table for col in on.find_all(exp.Column) if col.table} if on else set()
                left = [a for a in aliases if a['alias'] in referenced] or aliases[:1]
                aliases.append(right)
                if any(EXCLUDED in a['tables'] for a in [*left, right]):
                    continue
                entries.append({'id': f'{table_name}:{len(entries) + 1}', 'table': table_name,
                    'left': left, 'right': right, 'type': ' '.join(filter(None, (join.side, join.kind, 'JOIN'))),
                    'condition': on.sql(dialect='spark', comments=False) if on else
                                 'USING (' + ', '.join(x.sql() for x in using) + ')' if using else None,
                    'evidence': {'path': path, 'locator': f'{table_name} / JOIN {right["alias"]}', 'sha256': checksum}})
    return entries
