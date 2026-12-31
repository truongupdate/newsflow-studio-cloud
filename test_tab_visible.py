#!/usr/bin/env python
"""Quick test to verify Auto Video Publisher tab is registered."""

import sys
sys.path.insert(0, '.')

from app.ui.main_window import MainWindow
from PySide6.QtWidgets import QApplication

# Create app instance
app = QApplication.instance() or QApplication(sys.argv)

# Create main window
window = MainWindow()

# Get all tabs
tab_widget = None
for child in window.children():
    if hasattr(child, 'count'):  # Tab widget has count() method
        tab_widget = child
        break

if tab_widget:
    print(f"Found tab widget with {tab_widget.count()} tabs")
    print("\nTab list:")
    for i in range(tab_widget.count()):
        tab_name = tab_widget.tabText(i)
        print(f"  {i}: {tab_name}")
        
    # Check if Auto Video Publisher exists
    auto_pub_found = False
    for i in range(tab_widget.count()):
        if "Auto Video Publisher" in tab_widget.tabText(i):
            auto_pub_found = True
            print(f"\n? Auto Video Publisher tab found at index {i}")
            break
    
    if not auto_pub_found:
        print("\n? Auto Video Publisher tab NOT found")
else:
    print("Could not find tab widget")

app.quit()
