import ftfy, os
ROOT=os.getcwd()
out=open("_ftfy_test.txt","w",encoding="utf-8")
samples=[
 ("temp_vi.json", 8),
 ("temp_vi.json", 9),
 ("app/ui/reup_tab.py", 679),
 ("app/core/auto_translate/stages/translate.py", 548),
 ("tests/unit/test_render_backend.py", 610),
 ("tests/unit/test_render_backend.py", 869),
 ("pyproject.toml", 99),
]
files={}
for rel,_ in samples:
    if rel not in files:
        files[rel]=open(os.path.join(ROOT,rel),encoding="utf-8").read().splitlines()
for rel,ln in samples:
    raw=files[rel][ln-1]
    out.write(f"#### {rel} L{ln}\n RAW: {raw.strip()[:160]}\n FIX: {ftfy.fix_text(raw).strip()[:160]}\n\n")
out.close()
print("done")
