import sys,re,json,os
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
ART=re.compile("Ã[\u0080-\u00bf ]|Ä[a-z\u0080-\u00bf]|Æ[a-z\u0080-\u00bf]|á»|áº|â€|Â[\u00a0-\u00bf]")
res=json.load(open("_real.json",encoding="utf-8"))
for rel in res:
    if not os.path.exists(rel): continue
    t=open(rel,encoding="utf-8",errors="replace").read().splitlines()
    print("####",rel)
    c=0
    for i,l in enumerate(t,1):
        if ART.search(l) or "\ufffd" in l:
            print(f"  {i}: {l.strip()[:140]}"); c+=1
            if c>=10: break
    print()
