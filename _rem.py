import sys,re
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")
for rel in ["app/ui/reup_tab.py","tests/unit/test_render_service.py","tests/unit/test_script_service.py","tests/unit/test_video_pipeline_service.py","temp_vi.json"]:
    t=open(rel,encoding="utf-8").read().splitlines()
    print("####",rel)
    c=0
    for i,l in enumerate(t,1):
        if MOJ.search(l):
            print(f"  {i}: {l.strip()[:150]}"); c+=1
            if c>=12: break
    print()
