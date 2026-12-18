type Json = Record<string, any>;
export function candidateLane(candidate: Json): 'out_of_scope' | 'business_document' | 'warehouse_parser' | 'unclassified';
export function candidateRisk(candidate: Json): 'separate' | 'technical_batch' | 'business_review' | 'unclassified';
export function sourceChangeRows(sources?: Json[], runs?: Json[]): Json[];
export function buildGovernanceView(input?: {sources?: Json[]; runs?: Json[]; candidates?: Json[]; revisions?: Json[]; status?: Json|null}): Json;
