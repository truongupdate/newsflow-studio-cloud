import os,re
ROOT=os.getcwd()
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")
out=open("_intentional.txt","w",encoding="utf-8")
for rel in ["modules/nghitts_adapter.py","app/core/auto_translate/text_utils.py","app/tests/test_foreign_text_mask.py","app/providers/tts_edge.py","app/tests/test_auto_translate_stages.py","app/ui/youtube_upload_manager_broken.py"]:
    p=os.path.join(ROOT,rel)
    if not os.path.exists(p): continue
    t=open(p,encoding="utf-8").read()
    out.write("#### "+rel+"\n")
    for i,l in enumerate(t.splitlines(),1):
        if MOJ.search(l):
            out.write(f"  L{i}: {l.strip()[:160]}\n")
    out.write("\n")
out.close()
print("done")
