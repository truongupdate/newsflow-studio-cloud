import json,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
print(json.dumps(json.load(open("_applied.json",encoding="utf-8")),ensure_ascii=False,indent=1))
