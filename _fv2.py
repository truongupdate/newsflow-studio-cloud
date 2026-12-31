import sys,re
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
t=open("fix_encoding_v2.py",encoding="utf-8").read().splitlines()
for i,l in enumerate(t,1):
    if 1<=i<=120 and ("(" in l and "," in l and "'" in l):
        print(f"  {i}: {l.strip()[:120]}")
