import os,re,json
ROOT=os.getcwd()
# Patterns covering single + double mojibake + mixed leftover
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|[\u00c0-\u00ff]nh\b|Ä[a-z]|Æ[a-z]|á»|áº")
# Better: detect any latin1-block char that is a mojibake artifact next to ASCII letters
SUSPECT=re.compile("[\u00c0-\u00ff\u0102\u0103\u0110\u0111\u01a0\u01a1\u01af\u01b0]")
# But these include valid Vietnamese precomposed chars. Restrict to known artifact bigrams:
ART=re.compile("Ã[\u0080-\u00bf ]|Ä[a-z\u0080-\u00bf]|Æ[a-z\u0080-\u00bf]|á»|áº|â€|Â[\u00a0-\u00bf]|Ä\b|Ä\"|Ä'|Ä,|Ä\)")
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".toml",".yaml",".yml",".html",".srt",".vtt"}
def is_debris(rel):
    b=os.path.basename(rel).lower()
    if b.startswith("_"): return True
    for pre in ("temp_","errors_","fix_vi","comparison","backup_","real_errors","remaining_","final_check","check_value","hex_check","problem_area","bad_patterns","current_status","verification","verify_fix","file_comparison","raw_check","full_suite","comprehensive_report","translation_check","fix_all_encoding","fix_encoding_v2","fix_vi_guides","tmp_"):
        if b.startswith(pre): return True
    if "_broken" in b or "_clean" in b or "_before" in b or "_backup" in b or "_corrected" in b or "_fixed" in b or "_test.json" in b or "_new_temp" in b or "_before_restart" in b: return True
    if b in ("bao_cao_hoan_tat.txt","facebook_guide_verification.txt","utf8_fix_readme.md"): return True
    return False
res={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn); rel=os.path.relpath(p,ROOT)
        if is_debris(rel): continue
        try:
            if os.path.getsize(p)>6_000_000: continue
            txt=open(p,"rb").read().decode("utf-8",errors="replace")
        except: continue
        moj=len(ART.findall(txt)); repl=txt.count("\ufffd")
        if moj or repl: res[rel]={"moj":moj,"repl":repl}
json.dump(res,open("_real.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
for k,v in sorted(res.items(),key=lambda x:-(x[1]["moj"]+x[1]["repl"])):
    print(f"  moj={v['moj']:4d} repl={v['repl']:3d}  {k}")
print("REAL FILES WITH ISSUES:",len(res))
