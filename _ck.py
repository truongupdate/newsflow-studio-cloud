import ftfy,sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
cases=[
 "keeps working unchanged â€”",
 '"loading": "Loadingâ€¦",',
 "self._log(on_log, \"Visual detector: khÃng cÃ bbox\")",
 'raise ProviderError("KhÃng cÃ nứi dung hợp lể")',
 'banner_label="XÃ HỘI"',
 '"confirm_save_detail_message": "B?n c? mu?n l?u thay ??i kh?ng?",',
]
for s in cases:
    print("IN :",s)
    print("ENC:",ftfy.fix_encoding(s))
    print()
