"""Project trial-only GMV nodes over one version of the registered base metric."""
from datetime import date
from graphlib import CycleError, TopologicalSorter

from . import gmv_family
from .kb.service import Problem, checksum, encoded

# A fixed, completed day gives each SQL template a reproducible version independent of the user's dates.
_TEMPLATE_DAY = date(2000, 1, 2)


def family_view(base, binding):
    definitions = gmv_family.family_nodes(base)
    nodes = {node['id']: dict(node) for node in definitions}
    root = base['id']
    try:
        order = tuple(TopologicalSorter({key: node['depends_on'] for key, node in nodes.items()}).static_order())
    except CycleError:
        raise Problem('GMV 试算指标存在循环依赖。', 409) from None
    if (len(nodes) != len(definitions) or set(order) != set(nodes) or nodes.keys() != {root, *gmv_family.TRIAL_METRICS}
            or nodes[root]['depends_on'] or any(not nodes[key]['depends_on'] for key in nodes if key != root)):
        raise Problem('GMV 试算指标缺少基础定义或依赖关系。', 409)

    items = {}
    versions = {root: base['content_hash']}
    base_formula = nodes[root]['formula']
    available = base['can_trial'] and (binding is None or binding['queryable'])
    source = {field: base[field] for field in ('entity', 'measure', 'table', 'partition_column', 'event_time',
                                               'filters', 'source_sql', 'evidence')}
    limitations = [*base['limitations'], '历史确认与来源证据属于基础电商 GMV，当前分层公式仅供试算。']
    if binding is not None and not binding['queryable']:
        limitations.append('当前生效语义发布未开放基础 GMV 的试算。')
    for key in order:
        node = nodes[key]
        if key != root:
            dependencies = {dep: versions[dep] for dep in node['depends_on']}
            aggregation = 'percent_change' if key == gmv_family.DAY_CHANGE_RATE else base['aggregation']
            template_sql = gmv_family.compile_family_sql(key, _TEMPLATE_DAY, _TEMPLATE_DAY, _TEMPLATE_DAY)
            versions[key] = checksum(encoded({
                'compiler': 'ec-gmv-family-v1', 'sql_template': template_sql, 'node': node, 'dependencies': dependencies,
                'base_hash': base['content_hash'], 'base_formula': base_formula,
                'aggregation': aggregation, 'business_status': 'trial_definition',
            }))
            can_trial = available and node['can_trial'] and all(nodes[dep]['can_trial'] for dep in dependencies)
            items[key] = {
                **source, **node, 'definition': node['description'] + ' ' + base['definition'],
                'base_metric_id': root, 'base_content_hash': base['content_hash'],
                'base_business_status': base['business_status'], 'base_technical_status': base['technical_status'],
                'business_status': 'trial_definition', 'source_business_status': 'not_recorded', 'reviewer': None,
                'technical_status': 'awaiting_validation', 'aggregation': aggregation, 'alternatives': [],
                'limitations': limitations,
                'dependency_hashes': dependencies, 'content_hash': versions[key],
                'published': False, 'can_trial': can_trial,
            }
            nodes[key] = {**node, 'business_status': 'trial_definition', 'base_business_status': base['business_status']}
        else:
            can_trial = available and node['can_trial']
            nodes[key] = {**node, 'business_status': base['business_status']}
        nodes[key].update(content_hash=versions[key], can_trial=can_trial)
    family = {'id': root, 'label': '电商GMV', 'nodes': list(nodes.values())}
    return family, items


def dependency_graph(base_graph, items, metric_id):
    """Attach only the selected node's ancestors to the base source/evidence graph."""
    nodes, edges = [], []
    seen = {gmv_family.BASE}

    def visit(key):
        if key in seen:
            return
        seen.add(key)
        item = items[key]
        nodes.append({'id': key, 'kind': 'metric', 'label': item['label'],
                      'detail': {field: item[field] for field in ('definition', 'kind', 'formula', 'grain', 'window', 'unit')}})
        for dep in item['depends_on']:
            edges.append({'id': key + '->' + dep, 'source': key, 'target': dep, 'label': '依赖指标',
                          'status': 'reference', 'evidence': item['evidence']})
            visit(dep)

    visit(metric_id)
    return {**base_graph, 'nodes': nodes + base_graph['nodes'], 'edges': edges + base_graph['edges'],
            'content_hash': items[metric_id]['content_hash']}
