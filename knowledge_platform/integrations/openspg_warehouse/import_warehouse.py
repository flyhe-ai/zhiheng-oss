"""Validate user-supplied OpenSPG projections. No import or synchronization jobs."""
from pathlib import Path
from collections import Counter
from .model import COMMON, PROPS, RELATIONS, digest, encoded

def checked_bundle(bundle, *, check_sources=True):
    nodes=bundle['nodes'];edges=bundle['edges'];sources={s['path']:s for s in bundle['sources']}
    if digest(encoded({'sources':sources,'nodes':nodes,'edges':edges})) != bundle['contentHash']:
        raise ValueError('Bundle content hash mismatch')
    if bundle['namespace'] != 'ZhihengWarehouse'+bundle['contentHash'][:12]:
        raise ValueError('Snapshot namespace mismatch')
    if bundle['counts'] != dict(Counter(n['kind'] for n in nodes)) or bundle['edgeCount'] != len(edges):
        raise ValueError('Snapshot counts mismatch')
    identities=set()
    for n in nodes:
        kind=n['kind'];identity=(kind,n['id'])
        if kind not in PROPS or identity in identities:raise ValueError('Unknown or duplicate node')
        identities.add(identity)
        if set(n['properties'])-PROPS[kind]-COMMON-{'name'}:raise ValueError('Undeclared property')
        if any(not isinstance(v,str) for v in n['properties'].values()):raise ValueError('Metadata values must be Text')
    for e in edges:
        if (e['srcType'],e['label'],e['dstType']) not in RELATIONS:raise ValueError('Undeclared relation')
        if (e['srcType'],e['srcId']) not in identities or (e['dstType'],e['dstId']) not in identities:raise ValueError('Dangling edge')
    for source in sources.values() if check_sources else []:
        if digest(Path(source['path']).read_bytes()) != source['sha256']:
            raise ValueError(f'Source changed; prepare a new snapshot: {source["path"]}')


