type Quote = {quote?: unknown; locator?: unknown; evidence_id?: unknown};
type Declaration = {type:string; comment:string; line:string; locator:string; evidenceId:string};
export type DemopayField = {field:string; label:string; groups:string[]; ddl?:Declaration};
export type DemopayPropertyRows = {table:string; fields:DemopayField[]; groups:string[]};

// These labels translate identifiers for display. Only the DDL comment is source evidence.
const labels:Record<string,string> = {
  client_id:'调用方 ID', platform_id:'平台 ID', shop_id:'店铺 ID', parent_order_no:'父订单号',
  sub_order_no:'子订单号', sku_id:'SKU ID', order_event_id:'订单事件 ID', order_event_time:'订单事件时间',
  payment_event_id:'支付事件 ID', payment_method:'支付方式', payment_time:'支付时间',
  installment_transaction_no:'分期交易号', funder_id:'资方 ID', reported_paid_amount:'上报支付金额',
  vcc_amount:'VCC 金额', third_party_vcc_amount:'第三方 VCC 金额', refund_event_id:'退款事件 ID',
  refund_transaction_no:'退款交易号', original_installment_transaction_no:'原分期交易号',
  refunded_at:'退款时间', reported_refund_amount:'上报退款金额', discount_reverse_amount:'优惠冲回金额',
  supply_chain_sub_order_no:'供应链子单号', supply_price:'供货价', settlement_cost:'结算成本',
  shipped_at:'发货时间', tracking_no:'运单号', after_sale_event_id:'售后事件 ID',
  after_sale_event_time:'售后事件时间', after_sale_type:'售后类型', after_sale_status:'售后状态',
  supply_chain_child_order_no:'供应链子订单号', registered_mobile:'注册手机号',
};

function tableColumns(table:string, evidence:readonly Quote[]) {
  const cols = new Map<string,Declaration>();
  for (const item of evidence) {
    if (typeof item.quote !== 'string') continue;
    const lines=item.quote.trim().split(/\r?\n/);
    const header=lines[0].match(/^CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\w.]+)\s*\(\s*$/i);
    if (!header || header[1].replaceAll('`','').toLowerCase() !== table.toLowerCase()) continue;
    for (const line of lines.slice(1)) {
      if (/^\s*\)/.test(line)) break;
      // Require a whole declaration including its closing quote; evidence can end mid-line.
      const found=line.match(/^\s*,?\s*`?([a-z][a-z0-9_]*)`?\s+([a-z][a-z0-9_]*(?:\(\s*\d+(?:\s*,\s*\d+)?\s*\))?)\s+COMMENT\s+'((?:''|[^'])*)'\s*,?\s*$/i);
      if (found) cols.set(found[1],{type:found[2],comment:found[3].replaceAll("''","'"),line:line.trim(),
        locator:String(item.locator||''),evidenceId:String(item.evidence_id||'')});
    }
  }
  return cols;
}

export function readDemopayProperties(definition:Record<string,unknown>, evidence:readonly Quote[]):DemopayPropertyRows {
  const table=typeof definition.physical_table==='string'?definition.physical_table:'';
  const groups=Array.isArray(definition.attribute_groups)?definition.attribute_groups.filter((g):g is string=>typeof g==='string'):[];
  const ddl=tableColumns(table,evidence);
  const fields=new Map<string,DemopayField>();
  function add(field:string, group?:string) {
    const column=ddl.get(field);
    const label=column?.comment.split(/[：:（(]/,1)[0].trim()||labels[field]||field;
    const row=fields.get(field)||{field,label,groups:[],ddl:column};
    if (group&&!row.groups.includes(group)) row.groups.push(group);
    fields.set(field,row);
  }
  for (const group of groups) {
    const parts=group.match(/^([^：:]+)[：:]([\s\S]+)$/);
    if (!parts) continue;
    for (const value of parts[2].split(/[、，,]/)) {
      // Shorthand and free text (including source-table fields) stay in the group declaration.
      const name=value.trim().match(/^([a-z][a-z0-9_]*)(?:\s*为敏感字段)?$/);
      if (name) add(name[1],group);
    }
  }
  for (const field of ddl.keys()) add(field);
  return {table,fields:[...fields.values()],groups};
}
