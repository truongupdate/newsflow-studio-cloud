import sys,json,re
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
CORRUPT=re.compile("[a-zàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ][\u00c3\u00c2\u0102\u00ca\u00d4\u01a0\u01af]|[\u2039\u203a\ufffd]|[\u0080-\u009f]|\u00c6[a-zơ]|nÃ |hoÃ|cà \b")
for rel in ["app/core/services/tts_provider_system.py","app/core/services/subtitle_service.py","app/ui/youtube_upload_manager.py"]:
    t=open(rel,encoding="utf-8").read().splitlines()
    print("#### "+rel)
    for i,l in enumerate(t,1):
        if CORRUPT.search(l): print(f"L{i}|{l}")
    print()
