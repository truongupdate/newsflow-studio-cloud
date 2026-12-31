import ftfy,sys,re
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
MOJ=re.compile("[\u00c0-\u00c6][\u0080-\u00bf]|\u00e2\u0080|\u00e1\u00ba|\u00e1\u00bb")
samples=[
 'self.post_upload_action.addItem("Xóa vÄnh viá»…n", "delete")',
 'form.addRow("Tá»· lể", self.ratio)',
 '"cancel": "Há»§y",',
 '"group_overview": "Tá»”NG QUAN",',
 'section = ReupPanel("Chế đứ đĂng")',
]
for s in samples:
    f1=ftfy.fix_encoding(s)
    f2=ftfy.fix_encoding(f1)
    ft=ftfy.fix_text(s)
    print("IN :",s)
    print("E1 :",f1, "| moji:",len(MOJ.findall(f1)))
    print("E2 :",f2)
    print("TXT:",ft)
    print()
