import sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
t=open("app/ui/reup_tab.py",encoding="utf-8").read().splitlines()
for ln in [2729,3575,679]:
    l=t[ln-1]
    print(f"L{ln}:",l.strip()[:80])
    # find the mojibake substring and show codepoints
    for w in l.split('"'):
        if any(0xC0<=ord(c)<=0xFF for c in w):
            print("   frag:",repr(w),"codepoints:",[hex(ord(c)) for c in w if ord(c)>127])
    print()
