import os,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
t=open("modules/nghitts_adapter.py",encoding="utf-8").read().splitlines()
for i in range(674,692):
    print(f"{i+1}: {t[i]}")
