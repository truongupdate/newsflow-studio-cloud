# UTF-8 Encoding Fix for Vietnamese Text

## Problem
Vietnamese text displays as "?" characters in the application UI because Python on Windows does not use UTF-8 encoding by default.

## Solution

### Option 1: Environment Variable (RECOMMENDED)
Set the `PYTHONUTF8` environment variable before running the application:

**PowerShell:**
```powershell
$env:PYTHONUTF8='1'
python -m app_newsflow_legacy.main
```

**Command Prompt:**
```cmd
set PYTHONUTF8=1
python -m app_newsflow_legacy.main
```

### Option 2: System-wide Environment Variable
1. Open System Properties → Environment Variables
2. Add a new system variable:
   - Name: `PYTHONUTF8`
   - Value: `1`
3. Restart your IDE/terminal
4. Run the application normally

### Option 3: Launcher Script
Use the provided launcher script that automatically sets UTF-8 mode:

**Windows (Batch file):**
```cmd
newsflow-utf8.bat
```

**Python:**
```bash
python app_newsflow_legacy/launcher.py
```

## Verification
After applying the fix, Vietnamese text should display correctly:
- ✅ "Tên tài khoản" instead of "T?n t?i kho?n"
- ✅ "Đã đăng hôm nay" instead of "?? ??ng h?m nay"
- ✅ "Giới hạn/ngày" instead of "Gi?i h?n/ng?y"

## Technical Details
- The issue occurs because Windows Python defaults to CP1252 encoding
- Setting `PYTHONUTF8=1` forces Python to use UTF-8 for all I/O operations
- This affects JSON loading, file reading, and console output
- The fix is required on Windows only; Linux/Mac use UTF-8 by default
