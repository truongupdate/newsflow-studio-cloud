with open("app/ui/youtube_upload_manager.py", "r", encoding="utf-8") as f:
    lines = f.readlines()
    print("Total lines:", len(lines))
    idx = [i for i, l in enumerate(lines) if "YOUTUBE_ACCOUNT_SETUP_GUIDE" in l][0]
    print("Start line:", idx+1)
    idx_end = [i for i in range(idx+1, len(lines)) if lines[i].strip() == '"""'][0]
    print("End line:", idx_end+1)
    print("Lines to replace:", idx_end - idx + 1)
