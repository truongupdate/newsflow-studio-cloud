import os, re, json, ftfy
ROOT=os.getcwd()
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".toml",".yaml",".yml",".ini",".cfg",".csv",".html",".js",".ts",".css",".ps1",".sh",".xml",".srt",".vtt"}
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb|\u00c2[\u00a0-\u00bf]")
SKIP_LINES={ os.path.normpath("modules/nghitts_adapter.py"): {682} }
report={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn)
        try:
            if os.path.getsize(p)>6_000_000: continue
            raw=open(p,"rb").read()
            txt=raw.decode("utf-8")
        except Exception: continue
        rel=os.path.relpath(p,ROOT)
        skip=SKIP_LINES.get(os.path.normpath(rel),set())
        lines=txt.split("\n")
        changed=0
        for idx,l in enumerate(lines):
            if (idx+1) in skip: continue
            if MOJ.search(l):
                fixed=ftfy.fix_encoding(l)
                if fixed!=l and "\ufffd" not in fixed:
                    if len(MOJ.findall(fixed))<len(MOJ.findall(l)):
                        changed+=1
        if changed:
            report[rel]=changed
out=open("_fix_plan.json","w",encoding="utf-8")
json.dump(report,out,ensure_ascii=False,indent=1); out.close()
print("files that would change:",len(report),"| total lines:",sum(report.values()))
