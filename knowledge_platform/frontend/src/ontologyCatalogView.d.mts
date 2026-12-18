export function ontologyCatalogItems<T extends {asset_type:string}>(items?:T[]):T[];
export function analysisCatalogItems<T extends {asset_type:string}>(items?:T[]):T[];
import type {LiveRevision} from './liveRevisionState';
export type UnifiedCatalogCard = {
  id:string; label:string; asset_type:string; domain?:string;
  live?:LiveRevision; reference?:Record<string,any>;
};
export function unifiedOntologyCatalog(reference?:Record<string,any>[], published?:LiveRevision[], referenceHash?:string):UnifiedCatalogCard[];
export function catalogCardMatches(card:UnifiedCatalogCard, search:string, kind:string, domain:string):boolean;
