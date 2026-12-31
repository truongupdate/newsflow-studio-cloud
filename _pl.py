import os,re,sys,json
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
ROOT=os.getcwd()
# Precise corruption: chars that should never appear in this repo's correct VI/EN text
# 0xC3 Ã, 0xC6 Æ (not VN precomposed), 0x2039 ‹, 0x203A ›, control 0x80-0x9F, U+FFFD,
# also 'Â' (0xC2) followed by lowercase/space, and 'Ă'(0x102)/'Ă' mid-uppercase like TĂng
PREC=re.compile("[\u00c3\u00c6\u2039\u203a\ufffd]|[\u0080-\u009f]|\u00c2[a-zA-Z ]|T\u0102ng|nh\u1eadn di\u1ec3n l\u1eddi|nh\u1eadn di\u1ec3n l\u00e1i")
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".html",".srt",".vtt",".toml"}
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
        try: txt=open(p,"rb").read().decode("utf-8",errors="replace")
        except: continue
        hits=[(i,l) for i,l in enumerate(txt.splitlines(),1) if PREC.search(l)]
        if hits: res[rel]=hits
json.dump({k:[i for i,_ in v] for k,v in res.items()},open("_lossy_files.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
for rel,hits in sorted(res.items()):
    print("####",rel,f"({len(hits)})")
    for i,l in hits[:40]:
        print(f"  {i}: {l.strip()[:140]}")
    print()
print("PRECISE LOSSY FILES:",len(res),"LINES:",sum(len(v) for v in res.values()))
