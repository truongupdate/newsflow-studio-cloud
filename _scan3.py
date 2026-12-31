import os,re,sys,json
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
ROOT=os.getcwd()
markers=re.compile("[\u00c3\u00c6\u2039\u203a\ufffd]|[\u0080-\u009f]")
# subtle lossy vietnamese fragments seen in this repo
subtle=["diển","mất lái","lái thoại","nứi dung","hợp lể","thuức","liểu","kiềm tra","kiềm thử","duyểt","biá¿n","mÃi","ổn đá‹nh","vá‹ trí","về‹","quà","gứp","gọi","đác đ"]
sub_re=re.compile("|".join(re.escape(s) for s in subtle))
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
FALSEPOS={"app/core/auto_translate/text_utils.py":{1319},"app/core/foreign_text_mask.py":{654},"app/providers/translation_base.py":{558,582},"modules/nghitts_adapter.py":{682},"scripts/scan_hardcoded_vn.py":{21}}
res={}
for dp,dns,fns in os.walk(ROOT):
    dns[:]=[d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
    for fn in fns:
        if os.path.splitext(fn)[1].lower() not in TEXT_EXT: continue
        p=os.path.join(dp,fn); rel=os.path.relpath(p,ROOT).replace("\\","/")
        if debris(rel): continue
        try: txt=open(p,"rb").read().decode("utf-8",errors="replace")
        except: continue
        fp=FALSEPOS.get(rel,set())
        hits=[i for i,l in enumerate(txt.splitlines(),1) if i not in fp and (markers.search(l) or sub_re.search(l))]
        if hits: res[rel]=hits
print("FILES:",len(res),"LINES:",sum(len(v) for v in res.values()))
for k,v in sorted(res.items()): print(f"  {len(v):3d}  {k}")
