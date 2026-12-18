type Revision = Record<string, any>;

const designs = [
  {type: 'DWS', title: 'DWS 汇总', result: '汇总表设计', instruction: '确定统计粒度、分组维度、度量及可加总范围。'},
  {type: 'ADS', title: 'ADS 应用', result: '应用表设计', instruction: '按业务场景明确服务对象、输出粒度、指标口径及刷新周期。'},
  {type: 'report', title: '报表', result: '报表设计', instruction: '明确报表读者、筛选条件、行列维度、指标和授权范围。'},
] as const;

export function warehouseActionTemplates(revision: Revision) {
  const definition = revision.definition || {};
  const table = definition.physical_table || definition.source_table;
  if (revision.kind !== 'entity' || typeof table !== 'string' ||
      !/^dwd_ec\.[a-z][a-z0-9_]*$/.test(table) || !revision.semantic_id) return [];

  const identity = Array.isArray(definition.identity)
    ? definition.identity.filter((key: unknown) => typeof key === 'string').join(' + ') : '';
  return designs.map(design => {
    const description = '以 ' + table + ' 为输入，' + design.instruction;
    return {...design, description, values: {
      semantic_id: revision.semantic_id.length + design.type.length + 1 <= 105
        ? revision.semantic_id + '.' + design.type.toLowerCase() : undefined,
      name: revision.name + ' · ' + design.title,
      kind: 'action',
      description,
      subject: revision.semantic_id,
      inputs: [{name: 'source_table', type: 'string'}],
      outputs: [{name: 'design', type: 'string'}],
      preconditions: [
        identity ? '按修订中的身份键 ' + identity + ' 核对输入粒度及适用分区' : '核对输入记录粒度及适用分区',
        '确认输出粒度、关联放大风险及数据使用权限',
      ],
      execution_level: 'plan_only',
      evidence_ids: [],
    }};
  });
}
