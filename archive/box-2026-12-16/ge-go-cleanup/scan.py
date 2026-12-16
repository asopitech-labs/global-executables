import json, subprocess, sys, re, collections
REPO="/workspace/global-executables"
ref=sys.argv[1]
BAD_WIN={"CON","PRN","AUX","NUL","COM1","COM2","COM3","COM4","COM5","COM6","COM7","COM8","COM9","LPT1","LPT2","LPT3","LPT4","LPT5","LPT6","LPT7","LPT8","LPT9","COM¹","COM²","COM³","LPT¹","LPT²","LPT³"}
OK=re.compile(r'^[A-Za-z0-9._~+-]+$')
def go_elem_ok(e):
    if not e or e.count('.')==len(e) or e[-1]=='.' or not OK.match(e): return False
    short=e.split('.',1)[0]
    if short.upper() in BAD_WIN: return False
    t=short.rfind('~')
    if 0<=t<len(short)-1 and short[t+1:].isdigit(): return False
    return True
ls=subprocess.run(["git","-C",REPO,"ls-tree","-r",ref,"data/executables"],capture_output=True,text=True,check=True).stdout.splitlines()
shas=[l.split()[2] for l in ls]
p=subprocess.Popen(["git","-C",REPO,"cat-file","--batch"],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
import threading
def feed():
    for s in shas: p.stdin.write((s+"\n").encode())
    p.stdin.close()
threading.Thread(target=feed,daemon=True).start()
total=0; go_bad_names=set(); go_bad_only=set(); ws=set(); ws_eco=collections.Counter(); go_names=0
out=open(sys.argv[2],"w")
for _ in shas:
    hdr=p.stdout.readline().split(); n=int(hdr[2]); data=p.stdout.read(n); p.stdout.read(1)
    r=json.loads(data); total+=1; c=r["command"]
    ecos={pr.get("ecosystem") for pr in r["providers"]}
    if "go" in ecos:
        go_names+=1
        if not go_elem_ok(c):
            go_bad_names.add(c)
            if ecos=={"go"}: go_bad_only.add(c)
    if c!=c.strip():
        ws.add(c); ws_eco.update(ecos)
    if (("go" in ecos and not go_elem_ok(c)) or c!=c.strip()):
        out.write(json.dumps({"command":c,"ecosystems":sorted(e for e in ecos if e)})+"\n")
print(json.dumps({"ref":ref,"total":total,"go_names":go_names,"go_invalid":len(go_bad_names),"go_invalid_only_go":len(go_bad_only),"whitespace":len(ws),"whitespace_ecosystems":ws_eco,"union":len(go_bad_names|ws),"union_removed_records":len(go_bad_only|{c for c in ws})},default=str))
