type Json=Record<string,any>;
export function referenceSeed(asset:Json,kind:string,property?:Json){
 const values:Json={kind,name:asset.label,description:asset.business_definition||asset.definition?.description||asset.definition?.definition||''};
 if(kind==='property'){
  values.name=property?.label||'';values.description=property?.note||'';
  if(property?.table)values.table=property.table;
  if(property?.field)values.field=property.field;
  if(property?.data_type)values.data_type=property.data_type;
  if(typeof property?.nullable==='boolean')values.nullable=property.nullable;
 }
 if(kind==='relation'){values.name='';values.description='';}
 if(kind==='rule'){values.name='';values.description='';}
 return {values,blocks:[],search:asset.label,note:'参考来源：'+asset.label+'（'+asset.id+'）。请核对稳定业务ID、必要字段和来源证据；预填不代表已审核或正式生效。'};
}
