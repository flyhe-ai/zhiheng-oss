type SourceNote = {id: string; source: string; locator: string; quote: string};
export type DemopayRelation = {
  id: string;
  title: string;
  source: string;
  target: string;
  verb: string;
  keys: string[];
  cardinality: string;
  constraint: string;
  original: string;
  notes: SourceNote[];
  declaredKeys?: {source: string[]; target: string[]};
};

// Keys are exposed only for explicit "由 … 连接" or "按 … 关联" declarations.
// Identifiers mentioned later can describe event identity, a caution or a rejected key.
const physicalKey = '[A-Za-z_][A-Za-z0-9_]*(?:\\.[A-Za-z_][A-Za-z0-9_]*)*';
const declaredJoin = new RegExp('^(?:由|(?:远端规则)?按)\\s*(' + physicalKey +
  '(?:\\s*\\+\\s*' + physicalKey + ')*)\\s*(?:连接|关联)(?=[，。；,;]|$)');

const topicByTarget: Record<string, string> = {'支付成功事件': '支付', '退款成功事件': '退款'};
const commentKeys: Record<string, string> = {
  '调用方': 'client_id', '平台': 'platform_id', '店铺': 'shop_id', '父单': 'parent_order_no', '父订单': 'parent_order_no',
};

function matchingNotes(source: string, target: string, keys: string[], evidence: Record<string, unknown>[]) {
  const notes: SourceNote[] = [];
  for (const item of evidence) {
    if (!item || typeof item.quote !== 'string' || typeof item.locator !== 'string' ||
      typeof item.evidence_id !== 'string' || typeof item.source_name !== 'string' ||
      !/DDL|\.sql\b/i.test(item.source_name)) continue;
    for (const line of item.quote.split(/\r?\n/u)) {
      // A statement is linked only when the comment names the same role and the same complete
      // key set. Do not borrow names from the other half of a payment/refund comment.
      const clauses = line.trim().replace(/^\d+[.、]\s*/u, '').split(/[；;。]/u);
      const matches = clauses.some(clause => {
        if (source === '父订单' && target === 'SKU商品行') return /^同父订单不同SKU允许多行$/u.test(clause.trim());
        const join = /^(支付|退款)(?:仍)?按([^，；;。]+?)关联/u.exec(clause.trim());
        if (source !== '订单' || !join || join[1] !== topicByTarget[target] || !keys.length) return false;
        const names = join[2].split(/[、和与]/u).map(name => commentKeys[name]);
        return names.length === keys.length && keys.every(key => names.includes(key));
      });
      if (matches) notes.push({id: item.evidence_id, source: item.source_name, locator: item.locator, quote: line.trim()});
    }
  }
  return notes;
}

function textValue(value: unknown) {
  return typeof value === 'string' ? value.trim() : '';
}

function declaredKeys(value: unknown): string[] {
  if (typeof value === 'string') return value.trim() ? [value.trim()] : [];
  return Array.isArray(value) ? value.map(textValue).filter(Boolean) : [];
}

export function readRevisionCandidates(definition: Record<string, unknown>, evidence: Record<string, unknown>[] = []): DemopayRelation[] {
  const candidates = definition.relationship_candidates;
  if (!Array.isArray(candidates)) return [];
  return candidates.flatMap((candidate, index): DemopayRelation[] => {
    if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
      const title = textValue(candidate.relation) || textValue(candidate.relationship) || '候选关系 ' + (index + 1);
      return [{id: 'candidate-' + index, title, source: textValue(candidate.source), target: textValue(candidate.target),
        verb: '关联', keys: [], declaredKeys: {source: declaredKeys(candidate.source_keys), target: declaredKeys(candidate.target_keys)},
        cardinality: textValue(candidate.cardinality) || '未确认', constraint: textValue(candidate.state) || textValue(candidate.constraint),
        original: JSON.stringify(candidate), notes: []}];
    }
    if (typeof candidate !== 'string') return [];
    // Historical statements name local roles without assigning catalog endpoint IDs.
    const original = candidate.trim();
    if (!original) return [];
    const parts = /^([^：:\n]+)[：:]\s*([\s\S]+)$/u.exec(original);
    const title = parts?.[1].trim() || '候选关系 ' + (index + 1);
    const statement = parts?.[2].trim() || original;
    const includes = /^(.+?)包含(多个)?(.+)$/u.exec(title);
    const pair = /^([^与]+)与([^与]+)$/u.exec(title);
    const source = (includes?.[1] || pair?.[1] || '').trim();
    const target = (includes?.[3] || pair?.[2] || '').trim();
    const keys = declaredJoin.exec(statement)?.[1].split(/\s*\+\s*/) || [];
    const cardinality = includes?.[2] ? '可包含多个（候选声明）' : '未确认';
    return [{id: 'candidate-' + index, title, source, target, verb: includes ? '包含' : '关联',
      keys, cardinality, constraint: statement, original, notes: matchingNotes(source, target, keys, evidence)}];
  });
}

export const readDemopayRelations = readRevisionCandidates;

export function demopayRelationGraph(rows: DemopayRelation[]) {
  const drawable = rows.filter(row => row.source && row.target);
  const endpoints = new Set(drawable.flatMap(row => [row.source, row.target]));
  // IDs belong to this diagram only. Two role labels never identify or merge catalog records.
  const nodeId = (label: string) => 'role:' + label;
  return {
    nodes: Array.from(endpoints, label => ({id: nodeId(label), label, kind: '候选对象角色'})),
    edges: drawable.map(row => ({id: row.id, source: nodeId(row.source), target: nodeId(row.target),
      label: '候选' + row.verb, kind: 'relation'})),
  };
}
