export function analysisDimensionRows(items = [], entities = []) {
  const names = new Map(entities.map(item => [item.id, item.label]));
  return items.filter(item => item.asset_type === 'dimension').map(item => ({
    ...item,
    entity_label: names.get(item.entity) || item.entity || '未关联业务对象',
    mapping_table: item.physical?.table || item.definition?.physical_mapping?.table || '未登记',
    mapping_field: item.physical?.field || item.definition?.physical_mapping?.field || '未登记',
  }));
}
