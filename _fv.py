import sys,re
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")
t=open("fix_encoding_v2.py",encoding="utf-8").read().splitlines()
print("=== fix_encoding_v2.py moji lines ===")
for i,l in enumerate(t,1):
    if MOJ.search(l): print(f"  {i}: {l.strip()[:120]}")
