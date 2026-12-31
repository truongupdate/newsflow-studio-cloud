import os,re,json,ftfy
ROOT=os.getcwd()
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".toml",".yaml",".yml",".html",".srt",".vtt"}
# broad artifact detector incl CP1252 mojibake
ART=re.compile("Ã[\u0080-\u00bf ]|Ä[\u0080-\u00bf]|Æ[\u0080-\u00bf]|á»|áº|â€|Â[\u00a0-\u00bf]|Â[\u2013\u2014\u2018\u2019\u201c\u201d\u2026\u00b7]")
MY_HELPERS_PREFIX="_"
SKIP_LINES={os.path.normpath("modules/nghitts_adapter.py"):{682}}
report={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if fn.startswith("_"): continue
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn); rel=os.path.relpath(p,ROOT)
        try:
            if os.path.getsize(p)>6_000_000: continue
            txt=open(p,"rb").read().decode("utf-8")
        except: continue
        skip=SKIP_LINES.get(os.path.normpath(rel),set())
        pieces=txt.splitlines(keepends=True); changed=0; out=[]
        for idx,piece in enumerate(pieces):
            m=re.search(r"(\r\n|\r|\n)$",piece); nl=m.group(1) if m else ""
            body=piece[:len(piece)-len(nl)]
            if (idx+1) not in skip and ART.search(body):
                fixed=ftfy.fix_encoding(body)
                if (fixed!=body and "\ufffd" not in fixed
                        and len(ART.findall(fixed))<len(ART.findall(body))):
                    body=fixed; changed+=1
            out.append(body+nl)
        if changed:
            open(p,"w",encoding="utf-8",newline="").write("".join(out))
            report[rel]=changed
json.dump(report,open("_applied2.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
print("PASS2 FILES:",len(report),"LINES:",sum(report.values()))
for k,v in sorted(report.items(),key=lambda x:-x[1]): print(f"  {v:4d}  {k}")
