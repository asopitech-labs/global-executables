import sys, json, os, urllib.request, concurrent.futures as cf
sys.path.insert(0, '/workspace/ge-mcp/src')
from global_executables.model import shard, filename
BASE='https://raw.githubusercontent.com/asopitech-labs/global-executables/dictionary/data/executables'
def get(name):
    p=f'/workspace/audit/rec/{filename(name)}'
    if os.path.exists(p):
        t=open(p).read(); return json.loads(t) if t else None
    try:
        b=urllib.request.urlopen(f'{BASE}/{shard(name)}/{filename(name)}',timeout=30).read()
        open(p,'wb').write(b); return json.loads(b)
    except urllib.error.HTTPError as e:
        if e.code==404: open(p,'w').write(''); return None
        raise
def many(names):
    with cf.ThreadPoolExecutor(16) as ex: return dict(zip(names, ex.map(get,names)))
def provs(rec, eco=None):
    if not rec: return []
    return [(p['ecosystem'],p['package']) for p in rec['providers'] if eco is None or p['ecosystem']==eco]
