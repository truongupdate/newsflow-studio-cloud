import json
d=json.load(open("_enc_scan.json",encoding="utf-8"))
print("=== MOJIBAKE (reversible double-encoding) ===")
for k,v in sorted(d["mojibake"].items(), key=lambda x:-x[1]): print(f"  {v:5d}  {k}")
print("\n=== REPLACEMENT CHAR (lossy) ===")
for k,v in sorted(d["replacement"].items(), key=lambda x:-x[1]): print(f"  {v:5d}  {k}")
print("\n=== NOT UTF-8 ===")
for k in d["not_utf8"]: print("  ",k)
