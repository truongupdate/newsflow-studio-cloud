import sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
def show(rel,lns):
    t=open(rel,encoding="utf-8").read().splitlines()
    print("####",rel)
    for ln in lns:
        if ln-1<len(t): print(f"  {ln}: {t[ln-1].strip()[:130]}")
    print()
show("app/locales/en.json",[21,814,927])
show("app/core/services/tts_provider_system.py",[115,137,234])
show("app/core/database.py",[42,43,139])
show("app/core/services/translation_service.py",[392,1089,1113])
