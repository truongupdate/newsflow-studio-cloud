import os,re,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
ROOT=os.getcwd()
ART=re.compile("Ã[\u0080-\u00bf ]|Ä[\u0080-\u00bf]|Æ[\u0080-\u00bf]|á»|áº|â€|Â[\u00a0-\u00bf]|á‹|á›|á\x9f|nh\u0083|nh\u008f|nh\u0089|Â|nứi|khÃ|ChÆ|dá‹|lể\b|đề\b|đứng|đÆ°ợ")
# Better: detect lossy markers: these specific corrupt fragments
LOSSY=re.compile("khÃ|cà |ChÆ|dá‹|nứi|lể|đề |đứ|kÃ |yá¿|á‹|á—|Ã n|hoÃ|TĂng|cÃ |nÃ |trÆ|nhận diển|đÆ|báÂ|dÃƒ|trá |vá |rá—|quà|áÂ")
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".html",".srt",".vtt"}
def debris(rel):
    b=os.path.basename(rel).lower()
    if b.startswith("_"): return True
    for pre in ("temp_","errors_","fix_vi","comparison","backup_","real_errors","remaining_","final_check","check_value","hex_check","problem_area","bad_patterns","current_status","verification","verify_fix","file_comparison","raw_check","full_suite","comprehensive_report","translation_check","fix_all_encoding","fix_encoding_v2","fix_vi_guides","tmp_","bao_cao","facebook_guide_verification","utf8_fix"):
        if b.startswith(pre): return True
    for s in ("_broken","_clean","_before","_backup","_corrected","_fixed","_test.json","_new_temp","_before_restart"):
        if s in b: return True
    return False
res={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn); rel=os.path.relpath(p,ROOT)
        if debris(rel): continue
        try:
            txt=open(p,"rb").read().decode("utf-8",errors="replace")
        except: continue
        hits=[(i,l) for i,l in enumerate(txt.splitlines(),1) if LOSSY.search(l) or "\ufffd" in l]
        if hits: res[rel]=hits
for rel,hits in sorted(res.items()):
    print("####",rel,f"({len(hits)})")
    for i,l in hits[:30]:
        print(f"  {i}: {l.strip()[:140]}")
    print()
print("REAL LOSSY FILES:",len(res),"TOTAL LINES:",sum(len(v) for v in res.values()))
