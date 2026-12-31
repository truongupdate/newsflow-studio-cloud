import sys

with open("app/core/youtube_upload_manager.py", encoding="utf-8") as f:
    lines = f.readlines()

# Find YouTubeChannelConfig and add fields after note
for i, line in enumerate(lines):
    if 'note: str = ""' in line and i > 110 and i < 135:
        # Add group and oauth fields after note
        lines[i] = lines[i].rstrip() + '\n'
        lines.insert(i+1, '    group: str = ""\n')
        lines.insert(i+2, '    oauth_tokens_path: str = ""\n')
        print(f"Added fields at line {i+1}")
        break

with open("app/core/youtube_upload_manager.py", "w", encoding="utf-8") as f:
    f.writelines(lines)

print("OK: Added group and oauth_tokens_path to YouTubeChannelConfig")
