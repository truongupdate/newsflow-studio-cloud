import os,sys,re
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")
def show(rel, lines):
    t=open(rel,encoding="utf-8").read().splitlines()
    print("####",rel)
    for ln in lines:
        if ln-1 < len(t): print(f"  {ln}: {t[ln-1].strip()[:150]}")
    print()
show("app/ui/reup_tab.py",[416,420,587,679,702,798])
show("app/core/auto_translate/stages/translate.py",[548])
show("app/locales/en.json",[926,1200])
show("tests/unit/test_render_backend.py",[547,610,869])
show("pyproject.toml",[99])
# check fix_encoding_v2.py still has remaining moji (intentional?)
t=open("fix_encoding_v2.py",encoding="utf-8").read()
print("fix_encoding_v2.py remaining moji lines:", sum(1 for l in t.splitlines() if MOJ.search(l)))
