import sys
sys.stdout.reconfigure(encoding="utf-8",errors="backslashreplace")
t=open("app_newsflow_legacy/core/i18n.py",encoding="utf-8").read().splitlines()
for i in range(39,95):
    if i < len(t): print(f"{i+1}: {t[i]}")
