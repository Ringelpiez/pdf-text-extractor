#!/bin/bash
# Installations-Script für PDF Text Extractor v3.2

echo "========================================"
echo "  PDF Text Extractor v3.2 – Installation"
echo "========================================"
echo ""

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
command_exists() { command -v "$1" >/dev/null 2>&1; }

echo -e "${YELLOW}[1/5]${NC} Prüfe Python …"
if command_exists python3; then
    echo -e "${GREEN}✓${NC} $(python3 --version)"
else
    echo -e "${RED}✗${NC} Python 3 fehlt! sudo apt-get install python3 python3-pip"; exit 1
fi
if python3 -m venv --help &>/dev/null; then
    echo -e "${GREEN}✓${NC} python3-venv verfügbar"
else
    echo -e "${YELLOW}!${NC} Installiere python3-venv …"
    sudo apt-get install -y python3-venv python3-full
fi

echo ""
echo -e "${YELLOW}[2/5]${NC} Prüfe Tesseract OCR …"
if command_exists tesseract; then
    echo -e "${GREEN}✓${NC} $(tesseract --version | head -1)"
    if tesseract --list-langs 2>/dev/null | grep -q '^deu$'; then
        echo -e "${GREEN}✓${NC} Deutsch-Sprachpaket vorhanden"
    else
        echo -e "${YELLOW}!${NC} Installiere Deutsch-Sprachpaket …"
        sudo apt-get install -y tesseract-ocr-deu
    fi
else
    echo -e "${YELLOW}!${NC} Tesseract nicht gefunden – installiere …"
    sudo apt-get update -qq
    sudo apt-get install -y tesseract-ocr tesseract-ocr-eng tesseract-ocr-deu
    echo ""
    read -rp "Weitere Sprachpakete? (j/n): " resp
    if [[ "$resp" =~ ^([jJyY]) ]]; then
        echo "  1) Französisch  2) Spanisch  3) Italienisch  4) Alle  5) Überspringen"
        read -rp "Wahl (1-5): " lang
        case $lang in
            1) sudo apt-get install -y tesseract-ocr-fra ;;
            2) sudo apt-get install -y tesseract-ocr-spa ;;
            3) sudo apt-get install -y tesseract-ocr-ita ;;
            4) sudo apt-get install -y tesseract-ocr-fra tesseract-ocr-spa tesseract-ocr-ita ;;
        esac
    fi
fi

echo ""
echo -e "${YELLOW}[3/5]${NC} Prüfe poppler-utils …"
if command_exists pdftoppm; then
    echo -e "${GREEN}✓${NC} poppler-utils vorhanden"
else
    echo -e "${YELLOW}!${NC} Installiere poppler-utils …"
    sudo apt-get install -y poppler-utils
fi

echo ""
echo -e "${YELLOW}[4/5]${NC} Virtual Environment …"
VENV="pdf_extractor_venv"
if [ -d "$VENV" ] && [ ! -f "$VENV/bin/activate" ]; then
    echo -e "${YELLOW}!${NC} Beschädigte venv – entferne …"; rm -rf "$VENV"
fi
if [ -d "$VENV" ] && [ -f "$VENV/bin/activate" ]; then
    echo -e "${YELLOW}!${NC} venv existiert (wird aktualisiert)"
else
    python3 -m venv "$VENV" && echo -e "${GREEN}✓${NC} venv erstellt" || {
        echo -e "${RED}✗${NC} venv-Erstellung fehlgeschlagen!"
        echo "  sudo apt-get install python3-venv python3-full"; exit 1
    }
fi

echo ""
echo -e "${YELLOW}[5/5]${NC} Installiere Python-Pakete …"
source "$VENV/bin/activate"
pip install --quiet --upgrade pip
pip install --quiet PyQt5 PyMuPDF pdf2image pytesseract Pillow \
                    opencv-python-headless numpy pdfplumber
deactivate
echo -e "${GREEN}✓${NC} Pakete installiert"

cat > run_pdf_extractor.sh << 'EOF'
#!/bin/bash
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
export LIBGL_ALWAYS_SOFTWARE=1
export GALLIUM_DRIVER=softpipe
unset QT_QPA_PLATFORM_PLUGIN_PATH
if [ ! -f "pdf_extractor_venv/bin/activate" ]; then
    echo "Virtual Environment nicht gefunden – bitte ./install_linux.sh ausführen"; exit 1
fi
source pdf_extractor_venv/bin/activate
python3 pdf_extractor.py
deactivate
EOF
chmod +x run_pdf_extractor.sh

echo ""
echo -e "${GREEN}════════════════════════════════════${NC}"
echo -e "${GREEN}  Installation abgeschlossen!        ${NC}"
echo -e "${GREEN}════════════════════════════════════${NC}"
echo ""
echo -e "Starten: ${GREEN}./run_pdf_extractor.sh${NC}"
echo ""
echo "Hinweise:"
echo "  • MESA/ZINK-Fehler wird automatisch unterdrückt"
echo "  • OCR: Englisch + Deutsch vorinstalliert"
echo "  • Große PDFs (> 80 Seiten): automatische Speicherschonung"
