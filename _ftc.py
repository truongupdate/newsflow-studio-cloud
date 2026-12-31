import ftfy,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
pairs=[
 ("Đã dá»‹ch: {line.text}", "Đã dá»‹ch"),
 ("Ã„ÂÃƒÂ£ dáÂ»â€¹ch fallback: {text}", "Ã„ÂÃƒÂ£ dáÂ»â€¹ch fallback"),
]
for produce,assertstr in pairs:
    fp=ftfy.fix_encoding(produce); fa=ftfy.fix_encoding(assertstr)
    print("produce->",fp)
    print("assert ->",fa)
    print("startswith-consistent:", fp.startswith(fa))
    print()
# test "is_foreign_text" fixture
s='_is_foreign_text("Isaac Newton, Albert Einstein", "Tiáº¿ng Viểt")'
print("foreign:",ftfy.fix_encoding(s))
