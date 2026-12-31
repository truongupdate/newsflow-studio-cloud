import os,re,sys,json
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
ROOT=os.getcwd()
# Genuine corruption: lowercase letter + uppercase diacritic base (mid-word), or ‹ › control FFFD, or Æ anywhere
CORRUPT=re.compile("[a-zàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ][\u00c3\u00c2\u0102\u00ca\u00d4\u01a0\u01af]|[\u2039\u203a\ufffd]|[\u0080-\u009f]|\u00c6[a-zơ]|nÃ |hoÃ|cà \b")
EXCLUDE_DIRS={".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info"}
EXCLUDE_PREFIX=("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT={".py",".json",".md",".txt",".html",".srt",".vtt",".toml"}
TESTFIX={"tests/unit/test_render_service.py":{438},"tests/unit/test_script_service.py":{196},"tests/unit/test_video_pipeline_service.py":{86}}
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
        p=os.path.join(dp,fn); rel=os.path.relpath(p,ROOT).replace("\\","/")
        if debris(rel): continue
        if rel=="modules/nghitts_adapter.py": continue
        if rel=="scripts/scan_hardcoded_vn.py": continue
        try: txt=open(p,"rb").read().decode("utf-8",errors="replace")
        except: continue
        skip=TESTFIX.get(rel,set())
        hits=[(i,l) for i,l in enumerate(txt.splitlines(),1) if (i not in skip and CORRUPT.search(l))]
        if hits: res[rel]=hits
json.dump({k:[i for i,_ in v] for k,v in res.items()},open("_corrupt_files.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
for rel,hits in sorted(res.items()):
    print("####",rel,f"({len(hits)})")
    for i,l in hits[:50]:
        print(f"  {i}: {l.strip()[:150]}")
    print()
print("FILES:",len(res),"LINES:",sum(len(v) for v in res.values()))
