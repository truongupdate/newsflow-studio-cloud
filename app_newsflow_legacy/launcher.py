"""Wrapper script for NewsFlow AI Desktop to ensure UTF-8 encoding."""
import os
import sys

# Must set BEFORE importing any app modules
if sys.platform == 'win32':
    # Check if we're already in UTF-8 mode
    if not (hasattr(sys, 'flags') and getattr(sys.flags, 'utf8_mode', 0) == 1):
        # Restart with UTF-8 mode if not already set
        if not os.environ.get('_NEWSFLOW_UTF8_RESTARTED'):
            os.environ['PYTHONUTF8'] = '1'
            os.environ['PYTHONIOENCODING'] = 'utf-8'
            os.environ['_NEWSFLOW_UTF8_RESTARTED'] = '1'
            
            import subprocess
            # Re-execute with -X utf8
            args = [sys.executable, '-X', 'utf8'] + sys.argv
            sys.exit(subprocess.call(args))

# Now safe to import app
from app_newsflow_legacy.main import main

if __name__ == '__main__':
    sys.exit(main())
