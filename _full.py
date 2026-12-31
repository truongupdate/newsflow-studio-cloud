import sys,json
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
files=json.load(open("_corrupt_files.json",encoding="utf-8"))
# skip false positives and debris
SKIP={".tmp_pytest_node.txt","test_replace.py","app/core/auto_translate/text_utils.py","app/core/foreign_text_mask.py","app/providers/translation_base.py"}
SKIP_LINES={"app/core/foreign_text_mask.py":{654},"app/core/auto_translate/text_utils.py":{1319},"app/providers/translation_base.py":{558,582}}
for rel,lns in sorted(files.items()):
    if rel in SKIP: continue
    t=open(rel,encoding="utf-8").read().splitlines()
    print("#### "+rel)
    for ln in lns:
        if ln in SKIP_LINES.get(rel,set()): continue
        print(f"L{ln}|{t[ln-1]}")
    print()
