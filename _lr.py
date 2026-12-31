import os,re
ROOT=os.getcwd()
patt=re.compile(r"[A-Za-z]\?[A-Za-z]|[A-Za-z]\? [a-z]|\?[a-z]")
out=open("_lossy_real.txt","w",encoding="utf-8")
reals=["app/locales/vi.json","app_newsflow_legacy/locales/vi.json","app/core/reup/uploaders.py","app_newsflow_legacy/services/viral_scoring_service.py","app_newsflow_legacy/services/vietnamese_normalizer.py","tests/unit/test_image_filter.py","tests/unit/test_news_feed_service.py","app/tests/test_ai_video_factory_tabs.py","tests/integration/test_factcheck_integration.py","tests/unit/test_settings_panel.py","docs/facebook_real_integration_spec.md"]
for rel in reals:
    p=os.path.join(ROOT,rel)
    if not os.path.exists(p): continue
    t=open(p,encoding="utf-8",errors="replace").read()
    out.write("#### "+rel+"\n")
    for i,l in enumerate(t.splitlines(),1):
        if patt.search(l):
            out.write(f"  L{i}: {l.strip()[:170]}\n")
    out.write("\n")
out.close()
print("done")
