#!/bin/bash
# Start-Script für PDF Text Extractor v3.0

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# MESA/ZINK-Fix: Software-Rendering erzwingen
# Verhindert: "MESA: error: ZINK: failed to choose pdev"
export LIBGL_ALWAYS_SOFTWARE=1
export GALLIUM_DRIVER=softpipe

# Qt/OpenCV-Konflikt verhindern
unset QT_QPA_PLATFORM_PLUGIN_PATH

if [ ! -f "pdf_extractor_venv/bin/activate" ]; then
    echo "Virtual Environment nicht gefunden!"
    echo "Bitte zuerst ausführen: ./install_linux.sh"
    exit 1
fi

source pdf_extractor_venv/bin/activate
python3 pdf_extractor.py
deactivate
