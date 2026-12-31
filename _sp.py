import json
d=json.load(open("_fix_plan.json",encoding="utf-8"))
for k,v in sorted(d.items(),key=lambda x:-x[1]): print(f"{v:5d}  {k}")
