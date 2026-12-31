import os, re, json, sys

ROOT = os.path.dirname(os.path.abspath(__file__))

EXCLUDE_DIRS = {".venv",".git",".mypy_cache",".ruff_cache",".pytest_cache","node_modules","__pycache__",".hypothesis","models","third_party","newsflow_ai.egg-info",".kiro"}
EXCLUDE_PREFIX = ("pytest",".pytest","pytest-cache","analysis_","outputs","output","logs","test_images",".tmp",".superpowers")
TEXT_EXT = {".py",".json",".md",".txt",".toml",".yaml",".yml",".ini",".cfg",".csv",".html",".js",".ts",".css",".ps1",".sh",".xml",".srt",".vtt"}

# Reversible mojibake markers: UTF-8 bytes decoded as Latin-1/CP1252
MOJ = re.compile("[\u00c0-\u00c3\u00c4-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")

def walk():
    for dp, dns, fns in os.walk(ROOT):
        dns[:] = [d for d in dns if d not in EXCLUDE_DIRS and not d.startswith(EXCLUDE_PREFIX)]
        for fn in fns:
            if os.path.splitext(fn)[1].lower() in TEXT_EXT:
                yield os.path.join(dp, fn)

moj_files = {}
repl_files = {}
notutf = []
for p in walk():
    try:
        if os.path.getsize(p) > 5_000_000: continue
        raw = open(p,"rb").read()
    except Exception: continue
    rel = os.path.relpath(p, ROOT)
    try:
        txt = raw.decode("utf-8")
    except UnicodeDecodeError:
        notutf.append(rel); continue
    m = MOJ.findall(txt)
    if m:
        moj_files[rel] = len(m)
    if "\ufffd" in txt:
        repl_files[rel] = txt.count("\ufffd")

out = {"mojibake": moj_files, "replacement": repl_files, "not_utf8": notutf}
json.dump(out, open(os.path.join(ROOT,"_enc_scan.json"),"w",encoding="utf-8"), ensure_ascii=False, indent=1)
print("mojibake files:", len(moj_files))
print("replacement-char files:", len(repl_files))
print("not-utf8 files:", len(notutf))
