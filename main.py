#!/usr/bin/env python3
"""
Violin Practice Assistant — entry point.

Usage:
    python main.py
    python main.py path/to/piece.abc   # open a specific piece at launch
"""
import sys
import os

# Ensure the project root is on the path regardless of working directory
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

def main():
    # Dependency check with helpful messages
    missing = []
    try:
        import numpy  # noqa: F401
    except ImportError:
        missing.append("numpy")
    try:
        import sounddevice  # noqa: F401
    except ImportError:
        missing.append("sounddevice  (also needs system library: libportaudio2)")
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        missing.append("matplotlib")

    if missing:
        print("ERROR: Missing Python packages:")
        for pkg in missing:
            print(f"  • {pkg}")
        print("\nRun ./setup.sh to install everything automatically, or:")
        print("  pip install " + " ".join(p.split()[0] for p in missing))
        sys.exit(1)

    from src.ui import ViolinPracticeApp

    app = ViolinPracticeApp()

    # If a file path was passed on the command line, load it
    if len(sys.argv) > 1:
        path = sys.argv[1]
        if os.path.isfile(path):
            app.after(100, lambda: app._load_piece(path))
        else:
            print(f"Warning: file not found: {path}")

    app.mainloop()


if __name__ == '__main__':
    main()
