import os,re,json
ROOT=os.getcwd()
# Detect Vietnamese-with-? corruption: word chars with ? inside a token, in string values
# Heuristic: a ? immediately surrounded by letters (l?u, kh?ng) -> lossy diacritic loss
patt=re.compile(r"[A-Za-z]\?[A-Za-z]|[A-Za-z]\? [a-z]")
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info",".kiro"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".toml",".yaml",".yml",".html",".srt",".vtt"}
res={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn)
        try:
            if os.path.getsize(p)>5_000_000: continue
            t=open(p,encoding="utf-8",errors="replace").read()
        except: continue
        c=len(patt.findall(t))
        if c: res[os.path.relpath(p,ROOT)]=c
out=open("_lossy_q.txt","w",encoding="utf-8")
for k,v in sorted(res.items(),key=lambda x:-x[1]):
    out.write(f"{v:5d}  {k}\n")
out.close()
print("files with ?-in-word:",len(res))
