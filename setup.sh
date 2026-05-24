#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "=== Violin Practice Assistant — Setup ==="
echo

# Check for PortAudio (required by sounddevice)
if ! python3 -c "import sounddevice" 2>/dev/null; then
    if command -v apt-get &>/dev/null; then
        echo "[INFO] Installing PortAudio system library..."
        sudo apt-get install -y libportaudio2 portaudio19-dev python3-dev python3-tk
    elif command -v brew &>/dev/null; then
        echo "[INFO] Installing PortAudio via Homebrew..."
        brew install portaudio
    else
        echo "[WARN] Could not auto-install PortAudio."
        echo "       Please install it manually: libportaudio2 / portaudio"
    fi
fi

# Create virtual environment
if [ ! -d "venv" ]; then
    echo "[INFO] Creating virtual environment..."
    python3 -m venv venv
fi

# Activate and install
echo "[INFO] Installing Python dependencies..."
source venv/bin/activate
pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet

echo
echo "=== Setup complete! ==="
echo
echo "To run the application:"
echo "  source venv/bin/activate"
echo "  python main.py"
echo
echo "Or simply: ./run.sh"
