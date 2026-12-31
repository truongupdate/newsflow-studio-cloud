import os, re
ROOT=os.getcwd()
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")
out=open("_inspect_out.txt","w",encoding="utf-8")
def sample(rel, n=6):
    t=open(os.path.join(ROOT,rel),encoding="utf-8").read()
    out.write("#### "+rel+"\n")
    cnt=0
    for i,l in enumerate(t.splitlines(),1):
        if MOJ.search(l):
            try:
                fixed=l.encode("latin-1").decode("utf-8")
            except Exception as e:
                fixed="<no-roundtrip: %s>"%e
            out.write(f"  L{i} RAW: {l.strip()[:140]}\n")
            out.write(f"      FIX: {fixed.strip()[:140]}\n")
            cnt+=1
            if cnt>=n: break
    out.write("\n")
for rel in ["temp_vi.json","app/ui/reup_tab.py","app/locales/en.json","app/core/auto_translate/stages/translate.py","pyproject.toml","modules/nghitts_adapter.py","docs/hardcoded_vn_full.json","tests/unit/test_render_backend.py"]:
    sample(rel)
out.close()
print("done")
