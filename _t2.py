import sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
def dump(rel,lns):
    t=open(rel,encoding="utf-8").read().splitlines()
    print("#### "+rel)
    for ln in lns:
        print(f"L{ln}|{t[ln-1]}")
    print()
dump("app/core/services/tts_provider_system.py",[115,137,195,198,226,229,234,423,466,467])
