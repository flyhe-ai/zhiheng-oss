type CatalogEntry = {
  id:string; label?:string; business_status?:string; directory_only?:boolean; origin?:string;
  evidence?:{path?:string; locator?:string; sha256?:string}[]; content_hash?:string;
  source_sql?:string; tables?:string[]; table?:string; measure?:string; aggregation?:string;
  event_time?:string; partition_column?:string; filters?:string[]; source_changed?:boolean;
};
type Family = 'line_amount' | 'order_fee' | 'unreviewed';
export type TimeReport = {report_id:string; label:string; perspective:string; window:string; source_changed:boolean};
export type TimeView = {family:Family; title:string; comparison:string; scope:string; reports:TimeReport[]};

// Publications identify their immutable intake version and underlying Metabase evidence.
// Reusing a card number or display name cannot transfer a reviewed comparison to another query.
const reviewed = [
  {card:'card-9001.json', id:'mgi_c181b8321bf94878dad319fa673475c5', family:'line_amount',
    release:'f2b16f969f00499b87e085c412476abafcb709286c90627ae4e0600e70b1b4ba',
    source:'1e0dd003c7e9c2ea4d25826f852545dc290815d807a1bb89d4a3947212737155',
    perspective:'按月对照每日金额', window:'取昨日快照，以昨日所在月为本月，按下单日号对照本月和上月。'},
  {card:'card-9002.json', id:'mgi_f506b6c4d5648a3bb34e01d338875787', family:'order_fee',
    release:'bdf6e6fe3087ca75e902b379b53b11627a9f0a59de3c09d4325dbf7a680d68b9',
    source:'a1fb36fd1abef73aa6552d44ccce4fc27219ab72931029633c2b1d2de896d9c8',
    perspective:'分小时对照', window:'从昨日零点起，按下单小时分组，对照今日和昨日。'},
  {card:'card-9003.json', id:'mgi_fa0938ec3d255413c58f691061da5b6d', family:'order_fee',
    release:'25534e9b0270d8e51e5ed2b50183c990d2f1de8c5b3b5133db18938acbc4d959',
    source:'aab9d671d1f29407046dd9c497c2effd8fe37a13ed9e012e3ae43cb6bbb792dc',
    perspective:'当日汇总', window:'从今日零点起汇总为一个总额，日期用于筛选。'},
] as const;

// Read measure and scope from the visible snapshot, including the inner SUM
// behind card 9001's outer SUM(b.num). These extractors only handle reviewed SQL.
function reportScope(item:CatalogEntry, family:'line_amount'|'order_fee'):string {
  const sql=item.source_sql || '';
  const table=item.tables?.[0];
  if (!table) return '';
  if (family==='line_amount') {
    const field=sql.match(/\bsum\s*\(\s*cast\s*\(\s*(\w+)\s+as\s+double\b/i)?.[1];
    return field ? `在 ${table} 汇总 ${field}。报表按全部订单类型取数，10 类和类型为空的商品行都可能计入。` : '';
  }
  const conditions=Array.from(sql.matchAll(/^\s*and[ \t]+(.+)$/gim), match=>match[1].trim());
  return item.measure && conditions.length===2
    ? `在 ${table} 计算 ${item.measure}，订单过滤为 ${conditions.join(' AND ')}。` : '';
}

export function gmvTimeViews(items:CatalogEntry[]):TimeView[] {
  const base=items.find(item=>item.id==='ec_gmv' && item.business_status==='approved' && !item.directory_only);
  if (!base) return [];
  const standard=base.table==='dws_ec.dws_trade_order_detail' && base.measure==='order_amt'
    && base.aggregation==='sum' && base.event_time==='order_time' && base.partition_column==='data_dt'
    && base.filters?.length===1 && base.filters[0]==='order_create_type <> 10';
  const groups=new Map<Family,TimeView>();
  for (const profile of reviewed) {
    for (const item of items) {
      if (!item.directory_only || item.origin!=='metabase_card' || item.business_status!=='approved') continue;
      const ref=item.evidence?.find(ref=>ref.path===profile.card && ref.locator==='dataset_query');
      if (!ref?.sha256 || (item.id!==profile.id && ref.sha256!==profile.source)) continue;
      const verified=item.content_hash===profile.release && ref.sha256===profile.source;
      const scope=verified ? reportScope(item,profile.family) : '';
      const family=scope ? profile.family : 'unreviewed';
      let group=groups.get(family);
      if (!group) {
        const comparison=family==='line_amount' ? '订单范围有差异' : '与基础指标的金额待对账';
        group={
          family, title:{line_amount:'商品行成交金额',order_fee:'订单金额',unreviewed:'待比对的报表'}[family],
          comparison:family==='unreviewed' ? '上架版本待比对' : standard ? comparison : '基础口径待重新比对',
          scope:scope || '请查看该上架版本的原 SQL，重新核对金额、订单范围和时间分组。',
          reports:[],
        };
        groups.set(family,group);
      }
      group.reports.push({report_id:item.id,label:item.label || item.id,source_changed:!!item.source_changed,
        perspective:scope ? profile.perspective : '时间分组待核对', window:scope ? profile.window : ''});
    }
  }
  return Array.from(groups.values());
}
