"""
Cross-platform launcher for Finance Calc.
Works on Windows and Mac — opens the browser automatically.

Run with:  python run.py
"""

import threading
import webbrowser
import time
import sys
import os

# Make sure we're running from the project folder
os.chdir(os.path.dirname(os.path.abspath(__file__)))

# Import the Flask app
from app import app

URL = "http://localhost:5001"

def open_browser():
    """Wait a moment for Flask to start, then open the browser."""
    time.sleep(1.2)
    webbrowser.open(URL)

if __name__ == "__main__":
    print("=" * 40)
    print("  Finance Calc")
    print(f"  {URL}")
    print("  Press Ctrl+C to stop")
    print("=" * 40)

    # Open browser in background thread so Flask can start first
    threading.Thread(target=open_browser, daemon=True).start()

    try:
        app.run(debug=False, port=5001)
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(0)
