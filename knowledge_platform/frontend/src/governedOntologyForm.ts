export type OntologyFormValues = Record<string, any>;

const strings = (values: unknown) => Array.isArray(values)
  ? values.map(value => String(value || '').trim()).filter(Boolean)
  : [];

function keyPairs(values: unknown) {
  if (!Array.isArray(values)) return [];
  return values.map(value => ({
    source: String(value?.source || '').trim(),
    target: String(value?.target || '').trim(),
  })).filter(value => value.source && value.target);
}

function propertyMap(values: unknown) {
  if (!Array.isArray(values)) return {};
  return Object.fromEntries(values
    .filter(value => value?.name && value?.type)
    .map(value => [String(value.name).trim(), String(value.type).trim()]));
}

export function buildDefinition(kind: string, values: OntologyFormValues) {
  const description = String(values.description || '').trim();
  switch (kind) {
    case 'entity':
      return {description, identity: strings(values.identity)};
    case 'property':
      return {
        description,
        subject: values.subject,
        field: String(values.field || '').trim(),
        data_type: String(values.data_type || '').trim(),
        nullable: values.nullable,
        ...(String(values.table||'').trim()?{table:String(values.table).trim()}:{}),
      };
    case 'identity':
      return {description, subject: values.subject, keys: strings(values.keys), scope: String(values.scope || '').trim()};
    case 'relation':
      return {
        description,
        source: values.source,
        target: values.target,
        cardinality: values.cardinality,
        keys: keyPairs(values.keys),
        temporal: String(values.temporal || '').trim(),
      };
    case 'lifecycle':
      return {
        description,
        subject: values.subject,
        states: strings(values.states),
        transitions: (values.transitions || []).filter((item: OntologyFormValues) => item?.from && item?.to && item?.event)
          .map((item: OntologyFormValues) => ({from: item.from, to: item.to, event: item.event.trim()})),
      };
    case 'rule':
      return {description, inputs: strings(values.inputs), constraint: String(values.constraint || '').trim()};
    case 'action':
      return {
        description,
        subject: values.subject,
        preconditions: strings(values.preconditions),
        inputs: propertyMap(values.inputs),
        outputs: propertyMap(values.outputs),
        execution_level: values.execution_level,
      };
    case 'metric':
      return {
        description,
        unit: String(values.unit || '').trim(),
        grain: strings(values.grain),
        time: String(values.time || '').trim(),
        null_policy: values.null_policy,
      };
    case 'dimension':
      return {
        description,
        identity: strings(values.identity),
        field: String(values.field || '').trim(),
        data_type: String(values.data_type || '').trim(),
      };
    default:
      return {};
  }
}

export function formValuesFromDefinition(kind: string, definition: OntologyFormValues) {
  switch (kind) {
    case 'entity':
    case 'dimension':
      return {...definition, identity: strings(definition.identity)};
    case 'property':
      return {...definition, nullable: definition.nullable};
    case 'identity':
      return {...definition, keys: strings(definition.keys)};
    case 'relation':
      return {...definition, keys: keyPairs(definition.keys)};
    case 'lifecycle':
      return {...definition, states: strings(definition.states)};
    case 'rule':
      return {...definition, inputs: strings(definition.inputs)};
    case 'action':
      return {
        ...definition,
        preconditions: strings(definition.preconditions),
        inputs: Object.entries(definition.inputs || {}).map(([name, type]) => ({name, type})),
        outputs: Object.entries(definition.outputs || {}).map(([name, type]) => ({name, type})),
      };
    case 'metric':
      return {...definition, grain: strings(definition.grain)};
    default:
      return {...definition};
  }
}

export function definitionGaps(kind: string, definition: OntologyFormValues) {
  const gaps: string[] = [];
  if (['entity', 'property', 'identity', 'relation', 'lifecycle', 'rule', 'action', 'metric', 'dimension'].includes(kind)
    && !String(definition.description || '').trim()) gaps.push('业务说明');
  if (kind === 'entity' && !strings(definition.identity).length) gaps.push('唯一身份字段');
  if (kind === 'property') {
    if (!definition.subject) gaps.push('所属对象');
    if (!definition.field) gaps.push('物理字段');
    if (!definition.data_type) gaps.push('数据类型');
    if (typeof definition.nullable !== 'boolean') gaps.push('是否允许为空');
  }
  if (kind === 'relation') {
    if (!definition.source) gaps.push('起点对象');
    if (!definition.target) gaps.push('终点对象');
    if (!definition.cardinality) gaps.push('关系基数');
    if (!keyPairs(definition.keys).length) gaps.push('关联键');
    if (!definition.temporal) gaps.push('时间适用范围');
  }
  if (kind === 'identity') {
    if (!definition.subject) gaps.push('所属对象');
    if (!strings(definition.keys).length) gaps.push('身份键');
    if (!String(definition.scope || '').trim()) gaps.push('适用范围');
  }
  if (kind === 'lifecycle') {
    if (!definition.subject) gaps.push('所属对象');
    const states = new Set(strings(definition.states));
    const transitions = (definition.transitions || []).filter((item: OntologyFormValues) =>
      states.has(item?.from) && states.has(item?.to) && String(item?.event || '').trim());
    if (!transitions.length || transitions.length !== definition.transitions.length) gaps.push('状态转换');
  }
  if (kind === 'rule') {
    if (!strings(definition.inputs).length) gaps.push('适用对象');
    if (!String(definition.constraint || '').trim()) gaps.push('规则约束');
  }
  if (kind === 'action') {
    if (!definition.subject) gaps.push('所属对象');
    if (!strings(definition.preconditions).length) gaps.push('至少一个执行前提');
    const validFields = (fields: unknown) => !!fields && typeof fields === 'object' && !Array.isArray(fields)
      && Object.entries(fields as Record<string, unknown>).length > 0
      && Object.entries(fields as Record<string, unknown>).every(([name, type]) => name.trim() && typeof type === 'string' && type.trim());
    if (!validFields(definition.inputs)) gaps.push('至少一个动作输入字段及类型');
    if (!validFields(definition.outputs)) gaps.push('至少一个动作输出字段及类型');
    if (!['read_only', 'plan_only', 'external_approval'].includes(definition.execution_level)) gaps.push('执行权限');
  }
  if (kind === 'metric') {
    if (!String(definition.unit || '').trim()) gaps.push('计量单位');
    if (!strings(definition.grain).length) gaps.push('统计粒度');
    if (!String(definition.time || '').trim()) gaps.push('统计时间');
    if (!String(definition.null_policy || '').trim()) gaps.push('NULL 处理规则');
  }
  if (kind === 'dimension') {
    if (!strings(definition.identity).length) gaps.push('维度身份字段');
    if (!String(definition.field || '').trim()) gaps.push('来源字段');
    if (!String(definition.data_type || '').trim()) gaps.push('数据类型');
  }
  return gaps;
}

const candidateKinds: Record<string, string> = {
  term:'entity', column_attribute:'property', sql_attribute:'metric',
  joins:'relation', foreign_keys:'relation', semantic_fk:'relation',
  doc_entity:'entity', doc_relation:'relation', doc_property:'property',
  doc_metric:'metric', doc_action:'action', doc_rule:'rule',
};

export function relationFormFromDeclaration(row: OntologyFormValues) {
  if (row.outside_query_scope) return undefined;
  const condition = row.condition || {};
  const fields = (side: unknown): string[] => {
    if (typeof side !== 'string') return [];
    const parts = side.split('+').map(value => value.trim());
    return parts.every(part => /^[A-Za-z_][A-Za-z0-9_]*$/.test(part)) ? parts : [];
  };
  const left = fields(condition.left);
  const right = fields(condition.right);
  return {
    kind: 'relation',
    name: row.name,
    keys: left.length === right.length ? left.map((source, i) => ({source, target: right[i]})) : [],
    cardinality: ['one_to_one', 'one_to_many', 'many_to_one', 'many_to_many'].includes(condition.cardinality)
      ? condition.cardinality : undefined,
    evidence_ids: [],
  };
}

export function candidateForm(candidate: OntologyFormValues) {
  const payload = candidate.payload || {};
  const kind = candidateKinds[candidate.kind];
  const key = String(candidate.semantic_id || '').replace(/^biz:/, '').toLowerCase();
  return {
    kind,
    semantic_id: /^[a-z][a-z0-9_.-]{1,100}$/.test(key) ? 'biz:' + key : undefined,
    name: payload.name || payload.label || '',
    description: payload.description || undefined,
    field: kind === 'property' ? (payload.field || payload.column_id?.split('.').pop()) : undefined,
    nullable: typeof payload.nullable === 'boolean' ? payload.nullable : undefined,
    evidence_ids: (candidate.evidence?.refs || []).map((ref: OntologyFormValues) => ref.evidence_id).filter(Boolean),
  };
}
