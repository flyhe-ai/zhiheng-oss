type AnalysisCatalogItem = {
  id:string;
  label:string;
  asset_type:string;
  entity?:string;
  physical?:{table?:string;field?:string};
  definition?:{physical_mapping?:{table?:string;field?:string};description?:string};
  evidence?:Array<{path?:string;locator?:string;sha256?:string;excerpt?:string}>;
};
export function analysisDimensionRows(items?:AnalysisCatalogItem[], entities?:Array<{id:string;label:string}>):Array<AnalysisCatalogItem & {entity_label:string;mapping_table:string;mapping_field:string}>;
