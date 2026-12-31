# -*- coding: utf-8 -*-
"""
UTF-8 encoding setup for Windows
Must be imported BEFORE any other app modules
"""
import sys
import os

def setup_utf8_encoding():
    """Force UTF-8 encoding on Windows.
    
    This function checks if Python is running in UTF-8 mode.
    If not, it will restart the Python process with UTF-8 mode enabled.
    """
    # Check if already in UTF-8 mode
    if hasattr(sys, 'flags') and getattr(sys.flags, 'utf8_mode', 0) == 1:
        return  # Already in UTF-8 mode
    
    # Check if we've already tried to restart
    if os.environ.get('_NEWSFLOW_UTF8_RESTART') == '1':
        return  # Avoid infinite loop
    
    # Only restart on Windows where UTF-8 is not default
    if sys.platform == 'win32':
        # Set environment variables
        os.environ['PYTHONUTF8'] = '1'
        os.environ['PYTHONIOENCODING'] = 'utf-8'
        os.environ['_NEWSFLOW_UTF8_RESTART'] = '1'
        
        # Re-execute Python with -X utf8 flag
        import subprocess
        args = [sys.executable, '-X', 'utf8'] + sys.argv
        try:
            sys.exit(subprocess.call(args))
        except Exception:
            # If restart fails, continue with current process
            pass

# Run immediately on import
setup_utf8_encoding()
