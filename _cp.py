import sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
def cp(rel,ln):
    l=open(rel,encoding="utf-8").read().splitlines()[ln-1]
    print(f"{rel}:{ln}")
    print("  ",l.strip()[:120])
    print("   nonascii:", [(c,hex(ord(c))) for c in l if ord(c)>127][:30])
    print()
cp("app/core/foreign_text_mask.py",244)
cp("app/core/auto_translate/context.py",76)
cp("app/core/services/translation_service.py",392)
cp("app/core/services/tts_provider_system.py",137)
cp("app/core/database.py",42)
cp("app/locales/en.json",21)
