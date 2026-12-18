"""Resolve a particular source definition to its checked ecommerce trial template."""
from .ecommerce import SOURCE_CONTRACTS, SOURCE_FILES, checked_source
from .kb.service import Problem


def unavailable(reason):
    return {'metric_id': None, 'binding': None, 'reason': reason}


def candidate_trial(governance, row, actor, *, catalog=None):
    source = dict(row)
    if not source.get('intake_active', True):
        return unavailable('来源已移出当前采集范围。')
    if source.get('origin') != 'code_metric':
        return unavailable('该来源度量还没有绑定自己的只读试算模板。请先核实来源表、计算字段、过滤和时间映射。')
    metric_id = source.get('metric_id')
    if metric_id not in SOURCE_CONTRACTS or source.get('stable_key') != 'code:' + metric_id:
        return unavailable('当前代码指标尚无经过核查的只读试算模板。')
    if not isinstance(source.get('lineage'), dict):
        source = governance._public(row)
    lineage = source['lineage']
    if lineage.get('excluded_source'):
        return unavailable('来源表已被排除，需先核实替代来源及订单去重粒度。')
    if lineage.get('execution_scope') != 'existing_trial':
        return unavailable('该版本只用于治理，尚未核实试算映射。')
    if (actor.get('role') not in {'admin', 'reviewer'} or 'team' not in actor.get('groups', ())
            or actor.get('credential_kind') in {'api_key','integration'}):
        return unavailable('只读试算需要电商域审核权限。')
    try:
        catalog = catalog if catalog is not None else governance.ecommerce.catalog(actor)
        item = next(item for item in catalog['items'] if item['id'] == metric_id)
        checked_source(item)
        governance.check_code_evidence(source)
    except (StopIteration, Problem):
        return unavailable('当前试算模板与采集的来源映射无法核对。')
    if not item['can_trial']:
        return unavailable('当前模板暂不可执行，请核对来源及审核状态。')
    expected = {key: item[key] for key in ('measure', 'aggregation', 'event_time', 'filters', 'unit')}
    expected['tables'] = [item['table']]
    expected['grain'] = 'day'
    if metric_id == 'ec_gmv':
        expected['formula'] = 'SUM(order_amt)'
    if any(lineage.get(key) != value for key, value in expected.items()):
        return unavailable('采集记录的字段、过滤、时间、粒度或单位与当前模板有差异，请重新核对。')
    manifest = catalog['source_manifest']
    captured = {(ref.get('path'), ref.get('sha256')) for ref in source['evidence']}
    if source.get('source_revision') != manifest.get(SOURCE_FILES['metrics']) or any(
            (ref['path'], ref['sha256']) not in captured for ref in item['evidence']):
        return unavailable('该候选的来源摘要与当前模板版本不同，请重新采集并核对。')
    return {'metric_id': metric_id, 'reason': '', 'binding': {'id': source['id'], 'content_hash': source['content_hash']}}


def validate_candidate_trial(governance, reviews, actor, metric_id, binding, catalog):
    with governance.store.connect() as db:
        db.execute('BEGIN')
        current_actor = actor | governance._reviewer(db, actor)
        row = governance._item(db, binding['id'], current_actor)
        if row['content_hash'] != binding['content_hash']:
            raise Problem('该候选的来源版本已变化，请回到指标工作台重新核对。', 409)
        trial = candidate_trial(governance, row, current_actor, catalog=catalog)
        if trial['metric_id'] != metric_id:
            raise Problem(trial['reason'] or '所选指标与候选试算模板不匹配。', 409)
        standard, version = binding.get('standard_id'), binding.get('standard_version')
        if (standard is None) != (version is None):
            raise Problem('已治理指标试算需要同时指定指标及版本。', 422)
        result = dict(trial['binding'])
        if standard is not None:
            reviews.validate_trial(db, current_actor, standard, version, row['id'], row['content_hash'])
            result.update(standard_id=standard, standard_version=version)
        return result
