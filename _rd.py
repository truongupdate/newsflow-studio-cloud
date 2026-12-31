import os,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
ROOT=os.getcwd()
def chunk(rel, a, b):
    t=open(os.path.join(ROOT,rel),encoding="utf-8").read().splitlines()
    print("####",rel, f"L{a}-{b}")
    for i in range(a-1,min(b,len(t))):
        print(f"  {i+1}: {t[i]}")
    print()
chunk("app/tests/test_auto_translate_stages.py",615,710)
