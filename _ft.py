import ftfy,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
tests=[
 ("clean vietnamese","Xóa toàn bộ tin đã lưu? Thao tác này không thể hoàn tác."),
 ("clean code",'url = f"https://www.youtube.com/watch?v={x}"'),
 ("multi-layer",'ctx.log(f"DáÂ»â€¹ch: Ã„â€˜ÃƒÂ£ xuáÂºÂ¥t")'),
 ("simple moji","Đang chuẩn".encode("utf-8").decode("latin-1")),
 ("nbsp dot","Variant {n} Â· {words}"),
 ("intentional markers",'suspicious_tokens = ("Ã", "Â", "Ä‘", "Äƒ", "Æ°")'),
 ("english quotes",'isNew ? "New" : "Old"'),
]
for name,s in tests:
    fe=ftfy.fix_encoding(s)
    print(f"[{name}]")
    print("  in :",s)
    print("  enc:",fe, "  CHANGED" if fe!=s else "  same")
