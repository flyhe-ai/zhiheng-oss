type MetricSummary={id:string;label?:string;business_status?:string;directory_only?:boolean;origin?:string};
export type MetricFamilyNode = {
  id:string; label:string; kind:'atomic'|'derived'|'composite'; depends_on:string[];
  description:string; formula:string; grain:'day'|'hour'; window:'single_day'|'range'; unit:string; can_trial:boolean;
};
export type MetricFamily = {id:string;label:string;nodes:MetricFamilyNode[]};
const normalize=(value:string)=>value.normalize('NFKC').trim().toLocaleLowerCase();

export function catalogFamilyNodes(items:MetricSummary[], family?:MetricFamily):MetricFamilyNode[] {
  const metricIds = new Set(items.filter(item=>!item.directory_only && item.origin !== 'metabase_card').map(item=>item.id));
  return family?.nodes?.filter(node=>metricIds.has(node.id)) ?? [];
}

export function metricCatalogView<T extends MetricSummary>(items:T[],requestedId:string,confirmedOnly:boolean,search='',nodes:MetricFamilyNode[]=[]){
  const keyword=normalize(search);
  const family=new Map(nodes.map(node=>[node.id,node]));
  const inCatalog=(item:T)=>item.business_status==='approved'||family.has(item.id);
  const visible=items.filter(item=>(!confirmedOnly||inCatalog(item))&&(!keyword||
    [item.label||'',item.id,family.get(item.id)?.label||''].some(value=>normalize(value).includes(keyword))));
  return {items:visible,selectedId:visible.some(item=>item.id===requestedId)?requestedId:(visible[0]?.id||''),pendingCount:items.filter(item=>!inCatalog(item)).length};
}
