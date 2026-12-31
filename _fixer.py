import os, re, json, ftfy

ROOT=os.getcwd()
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".toml",".yaml",".yml",".ini",".cfg",".csv",".html",".js",".ts",".css",".ps1",".sh",".xml",".srt",".vtt"}
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb|\u00c2[\u00a0-\u00bf]")

# my own diagnostic helper files - do not modify, will delete later
MY_HELPERS={"_scan.py","_show.py","_inspect.py","_inspect_out.txt","_intent.py","_intentional.txt",
 "_lossyq.py","_lossy_q.txt","_lr.py","_lossy_real.txt","_rd.py","_rd2.py","_rd3.py","_ft.py","_ftc.py",
 "_ftfy_test.py","_ftfy_test.txt","_dry.py","_fix_plan.json","_sp.py","_print.py","_enc_scan.json",
 "_encoding_report.json","_fixer.py","_apply.py"}
SKIP_LINES={ os.path.normpath("modules/nghitts_adapter.py"): {682} }

report={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if fn in MY_HELPERS: continue
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn)
        try:
            if os.path.getsize(p)>6_000_000: continue
            raw=open(p,"rb").read()
            txt=raw.decode("utf-8")
        except Exception: continue
        rel=os.path.relpath(p,ROOT)
        skip=SKIP_LINES.get(os.path.normpath(rel),set())
        pieces=txt.splitlines(keepends=True)
        changed=0; new_pieces=[]
        for idx,piece in enumerate(pieces):
            # split trailing newline chars
            m=re.search(r"(\r\n|\r|\n)$",piece)
            nl=m.group(1) if m else ""
            body=piece[:len(piece)-len(nl)]
            if (idx+1) not in skip and MOJ.search(body):
                fixed=ftfy.fix_encoding(body)
                if (fixed!=body and "\ufffd" not in fixed
                        and len(MOJ.findall(fixed))<len(MOJ.findall(body))):
                    body=fixed; changed+=1
            new_pieces.append(body+nl)
        if changed:
            newtxt="".join(new_pieces)
            open(p,"w",encoding="utf-8",newline="").write(newtxt)
            report[rel]=changed
json.dump(report,open("_applied.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
print("FILES FIXED:",len(report),"| LINES FIXED:",sum(report.values()))
