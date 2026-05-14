#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF Text Extractor – Version 3.2
=================================
Änderungen gegenüber v3.1:
  • Spalten-Erkennung v4: Vollständig überarbeitetes Histogramm-Verfahren.
    Nur Blöcke, die klar einer Spalte zugehören (beginnen UND enden innerhalb
    der eigenen Seitenhälfte), fließen ins Histogramm ein. Zentrierte Blöcke
    (Titel, Zitate, Kapitelüberschriften) und breitformatige Blöcke stören die
    Lücken-Erkennung nicht mehr.
    Konkretes Problem vorher: „Table of Contents" x0=113..x1=499 füllte das
    gesamte Histogramm und verhinderte die Erkennung der Spaltenmitte.
  • Alle Fixes aus v3.0/v3.1 (Dropcap, Silbentrennung, Bullets, HF) bleiben.
"""

import sys, os, re, subprocess, importlib.util
from pathlib import Path
from collections import Counter

# ── MESA / Qt-Fix ─────────────────────────────────────────────────────────
os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
os.environ.setdefault("GALLIUM_DRIVER", "softpipe")
os.environ.pop("QT_QPA_PLATFORM_PLUGIN_PATH", None)

# ── Abhängigkeiten ─────────────────────────────────────────────────────────
REQUIRED_PACKAGES = {
    'PyQt5':       'PyQt5',
    'fitz':        'PyMuPDF',
    'pdf2image':   'pdf2image',
    'pytesseract': 'pytesseract',
    'PIL':         'Pillow',
    'cv2':         'opencv-python-headless',
    'numpy':       'numpy',
    'pdfplumber':  'pdfplumber',
}

def _check_deps():
    return [pkg for mod, pkg in REQUIRED_PACKAGES.items()
            if importlib.util.find_spec(mod) is None]

def _install(packages):
    for p in packages:
        print(f"  Installiere {p} …")
        subprocess.check_call([sys.executable, "-m", "pip",
                               "install", "--quiet", p])

_missing = _check_deps()
if _missing:
    print("Fehlende Pakete:")
    for p in _missing: print(f"  - {p}")
    if input("\nJetzt installieren? (j/n): ").strip().lower() \
            in ('j','ja','y','yes'):
        try:
            _install(_missing)
            print("Fertig – bitte neu starten.")
        except Exception as e:
            print(f"Fehler: {e}")
        sys.exit(0)
    else:
        sys.exit(1)

# ── Imports ────────────────────────────────────────────────────────────────
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QPushButton, QVBoxLayout,
    QWidget, QLabel, QFileDialog, QTextEdit, QProgressBar,
    QMessageBox, QHBoxLayout, QGroupBox, QCheckBox,
)
from PyQt5.QtCore import QThread, pyqtSignal, Qt
from PyQt5.QtGui import QFont

import fitz
from pdf2image import convert_from_path
import pytesseract
from PIL import Image
import pdfplumber

# ── Konstanten ─────────────────────────────────────────────────────────────
HEADER_FOOTER_MAX_SIZE = 9.0    # pt ≤ → HF-Kandidat
HEADER_ZONE            = 0.06   # obere 6 % der Seite
FOOTER_ZONE            = 0.06   # untere 6 % der Seite
RECURRENCE_THRESHOLD   = 0.35   # Texte: ab 35 % Wiederholung → HF-Muster
RECURRENCE_NUMBERS     = 0.60   # Zahlen: ab 60 % → HF-Muster
DROPCAP_MIN_SIZE       = 20.0   # pt – Mindestgröße für Dropcap-Erkennung
OCR_LANG               = "eng+deu"
AUTOSAVE_EVERY         = 20
LARGE_PDF_THRESHOLD    = 80
COL_HIST_BIN           = 8      # px pro Histogramm-Bin
# Spalten-Zonen: Blöcke die klar links/rechts beginnen
COL_LEFT_ZONE          = 0.30   # x0 < pw * 0.30  → klar links
COL_RIGHT_ZONE         = 0.45   # x0 > pw * 0.45  → klar rechts


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  Text-Helfer                                                             ║
# ╚══════════════════════════════════════════════════════════════════════════╝

def fix_hyphenation(text: str) -> str:
    text = re.sub(r'\xad[ ]?\n', '', text)
    text = re.sub(r'([a-zäöüßA-ZÄÖÜ])-\n([a-zäöüß])', r'\1\2', text)
    return text

def fix_bullets(text: str) -> str:
    text = re.sub(r'^[\s]*(■|●|•|○|▪|▸|◆|□)\s*',
                  '- ', text, flags=re.MULTILINE)
    text = re.sub(r'^0 (?=[A-ZÄÖÜ"\'„\d\-])',
                  '- ', text, flags=re.MULTILINE)
    return text

def normalize_initials(text: str) -> str:
    def _c(m): return m.group(0).replace('.','').replace(' ','')
    return re.sub(r'\b(?:[A-ZÄÖÜ]\.){2,}', _c, text)

def clean_text(text: str) -> str:
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

def text_quality(text: str) -> float:
    if not text or not text.strip(): return 0.0
    words = text.split()
    if not words: return 0.0
    good = sum(1 for w in words
               if re.search(r'[a-zA-ZäöüÄÖÜß]{2,}', w))
    return good / len(words)

def is_standalone_page_number(line: str) -> bool:
    s = line.strip()
    return bool(re.fullmatch(
        r'\d{1,4}|[-–]\s*\d{1,4}\s*[-–]|Seite\s+\d+|Page\s+\d+',
        s, re.I))


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  Spalten-Erkennung v4                                                    ║
# ╚══════════════════════════════════════════════════════════════════════════╝

def detect_columns(content_blocks: list, page_width: float) -> list:
    """
    Erkennt Textspalten via X-Histogramm (v4).

    Kernverbesserung: Nur Blöcke, die klar einer Spalte angehören, werden
    für das Histogramm verwendet:
      - Klar-links:  x0 < 30 % der Seitenbreite
                     UND x1 < Seitenmitte + 5 % Toleranz
      - Klar-rechts: x0 > 45 % der Seitenbreite

    Zentrierte Blöcke (Kapitelüberschriften, Zitate), Vollbreite-Blöcke
    (Logos, breite Titel) werden ausgeschlossen und stören den Gap nicht.
    Sie werden beim Aufbau der Ausgabe der Spalte nach ihrer x0-Position
    zugeordnet.

    Gibt Liste von (x_start, x_end)-Tupeln zurück (1 oder 2 Spalten).
    """
    half = page_width / 2

    # Blöcke, die eindeutig einer Spalte zugehören
    clear_left = [b for b in content_blocks
                  if b['x0'] < page_width * COL_LEFT_ZONE
                  and b['x1'] < half + page_width * 0.05
                  and len(b['full']) > 5]
    clear_right = [b for b in content_blocks
                   if b['x0'] > page_width * COL_RIGHT_ZONE
                   and len(b['full']) > 5]

    # Mind. 2 Blöcke pro Spalte nötig
    if len(clear_left) < 2 or len(clear_right) < 2:
        return [(0, page_width)]

    # Histogramm nur aus klar zugeordneten Blöcken
    n_bins = int(page_width / COL_HIST_BIN) + 1
    histo  = [0] * n_bins
    for b in clear_left + clear_right:
        b0 = int(b['x0'] / COL_HIST_BIN)
        b1 = int(b['x1'] / COL_HIST_BIN)
        for i in range(b0, min(b1 + 1, n_bins)):
            histo[i] += 1

    # Längste leere Zone in der Seitenmitte (25 %–75 %)
    lo = int(page_width * 0.25 / COL_HIST_BIN)
    hi = int(page_width * 0.75 / COL_HIST_BIN)

    best_start, best_len = None, 0
    cur_start,  cur_len  = None, 0
    for i in range(lo, hi):
        if histo[i] == 0:
            if cur_start is None: cur_start = i; cur_len = 1
            else: cur_len += 1
            if cur_len > best_len:
                best_len   = cur_len
                best_start = cur_start
        else:
            cur_start = None; cur_len = 0

    if best_len >= 1 and best_start is not None:
        gc = (best_start + best_len / 2) * COL_HIST_BIN
        if page_width * 0.25 <= gc <= page_width * 0.75:
            return [(0, gc), (gc, page_width)]

    # Fallback: direkte Grenze zwischen max(x1 links) und min(x0 rechts)
    lmx1 = max(b['x1'] for b in clear_left)
    rmx0 = min(b['x0'] for b in clear_right)
    if rmx0 > lmx1:
        gc = (lmx1 + rmx0) / 2
        if page_width * 0.25 <= gc <= page_width * 0.75:
            return [(0, gc), (gc, page_width)]

    return [(0, page_width)]


def assign_column(block: dict, columns: list) -> int:
    """Gibt den Spalten-Index eines Blocks zurück (nach x0)."""
    for ci, (xs, xe) in enumerate(columns):
        if block['x0'] < xe:
            return ci
    return len(columns) - 1


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  Seitentext-Extraktion (PyMuPDF)                                         ║
# ╚══════════════════════════════════════════════════════════════════════════╝

def extract_page_text(fitz_page) -> str:
    """
    Extrahiert eingebetteten Text einer Seite:
    - Bilder ignoriert
    - Kopf-/Fußzeilen per Schriftgröße + Y-Zone ignoriert
    - Spalten automatisch erkannt (Histogramm v4)
    - Innerhalb jeder Spalte Y-sortiert, Spalten L→R ausgegeben
    - Dropcaps mit nachfolgendem Block verbunden
    - Soft-Hyphen-Silbentrennung aufgehoben
    """
    page_h = fitz_page.rect.height
    page_w = fitz_page.rect.width
    raw_blocks = fitz_page.get_text(
        "dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]

    dropcap_list = []
    content_list = []

    for bi, block in enumerate(raw_blocks):
        if block.get("type") != 0:
            continue
        bbox     = block.get("bbox", [0, 0, 0, 0])
        y_center = (bbox[1] + bbox[3]) / 2
        all_spans = [s for line in block.get("lines", [])
                     for s in line.get("spans", [])]
        if not all_spans:
            continue
        max_sz    = max(s.get("size", 0) for s in all_spans)
        full_text = "".join(s.get("text", "") for s in all_spans).strip()
        if not full_text:
            continue

        # Kopf-/Fußzeile → ignorieren
        if (max_sz <= HEADER_FOOTER_MAX_SIZE
                or y_center < page_h * HEADER_ZONE
                or y_center > page_h * (1 - FOOTER_ZONE)):
            continue

        entry = {
            'bi': bi, 'block': block, 'bbox': bbox,
            'x0': bbox[0], 'x1': bbox[2],
            'y0': bbox[1], 'y1': bbox[3],
            'max_sz': max_sz, 'full': full_text,
        }

        # Dropcap: genau 1 Buchstabe, große Schrift
        if (len(full_text) == 1 and full_text.isalpha()
                and max_sz >= DROPCAP_MIN_SIZE):
            dropcap_list.append(entry)
        else:
            content_list.append(entry)

    # Spalten erkennen
    columns = detect_columns(content_list, page_w)

    # Dropcap → nächsten Content-Block zuordnen
    dropcap_map: dict = {}
    for dc in dropcap_list:
        dc_x1, dc_y0, dc_y1 = dc['x1'], dc['y0'], dc['y1']
        best_bi, best_dist = None, float('inf')
        for ne in content_list:
            nb = ne['bbox']
            if (nb[1] >= dc_y0 - 5
                    and (nb[0] >= dc_x1 - 10
                         or not (nb[3] < dc_y0 or nb[1] > dc_y1 + 30))):
                dist = abs(nb[1] - dc_y0) + abs(nb[0] - dc_x1)
                if dist < best_dist:
                    best_dist = dist
                    best_bi   = ne['bi']
        if best_bi is not None:
            dropcap_map[best_bi] = dc['full']

    # Text spaltenweise aufbauen (L → R, innerhalb der Spalte Y-sortiert)
    lines_out = []
    for ci in range(len(columns)):
        col_blocks = sorted(
            [b for b in content_list
             if assign_column(b, columns) == ci],
            key=lambda b: (b['y0'], b['x0'])
        )
        for ne in col_blocks:
            block_lines = []
            for line in ne['block'].get("lines", []):
                parts = [s.get("text", "")
                         for s in line.get("spans", [])
                         if s.get("text", "")]
                lt = "".join(parts)
                if lt.strip():
                    block_lines.append(lt)
            if not block_lines:
                continue
            block_text = "\n".join(block_lines)
            # Dropcap voranstellen
            if ne['bi'] in dropcap_map:
                letter   = dropcap_map[ne['bi']]
                stripped = block_text.lstrip()
                block_text = (letter + stripped
                              if stripped and stripped[0].islower()
                              else letter + block_text)
            lines_out.append(block_text)

    return fix_hyphenation("\n".join(lines_out))


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  Kopf-/Fußzeilen-Erkennung                                               ║
# ╚══════════════════════════════════════════════════════════════════════════╝

def collect_hf_patterns(doc) -> set:
    total   = len(doc)
    counter = Counter()
    for pi in range(total):
        page = doc[pi]
        ph   = page.rect.height
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            bbox     = block.get("bbox", [0, 0, 0, 0])
            y_center = (bbox[1] + bbox[3]) / 2
            all_spans = [s for line in block.get("lines", [])
                         for s in line.get("spans", [])]
            if not all_spans:
                continue
            max_sz    = max(s.get("size", 0) for s in all_spans)
            full_text = "".join(s.get("text", "") for s in all_spans).strip()
            if not full_text:
                continue
            if (max_sz <= HEADER_FOOTER_MAX_SIZE
                    or y_center < ph * HEADER_ZONE
                    or y_center > ph * (1 - FOOTER_ZONE)):
                counter[full_text] += 1
    patterns = set()
    for text, count in counter.items():
        ratio = count / total
        if re.fullmatch(r'\d{1,4}', text.strip()):
            if ratio >= RECURRENCE_NUMBERS:
                patterns.add(text)
        elif ratio >= RECURRENCE_THRESHOLD:
            patterns.add(text)
    return patterns

def remove_hf_lines(text: str, patterns: set) -> str:
    if not patterns:
        return text
    return '\n'.join(
        l for l in text.split('\n')
        if l.strip() not in patterns
        and not is_standalone_page_number(l.strip())
    )


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  Tabellen (pdfplumber)                                                   ║
# ╚══════════════════════════════════════════════════════════════════════════╝

def extract_tables(plumber_page) -> list:
    results = []
    try:
        tables = plumber_page.extract_tables()
        if not tables:
            return results
        for ti, table in enumerate(tables, 1):
            if not table:
                continue
            col_w: list = []
            for row in table:
                for ci, cell in enumerate(row or []):
                    val = str(cell or '').strip()
                    if ci >= len(col_w):
                        col_w.append(len(val))
                    else:
                        col_w[ci] = max(col_w[ci], len(val))
            lines = []
            for row in table:
                parts = []
                for ci, cell in enumerate(row or []):
                    val = str(cell or '').strip().replace('\n', ' ')
                    w = col_w[ci] if ci < len(col_w) else 10
                    parts.append(val.ljust(w))
                lines.append('  '.join(parts).rstrip())
            results.append((ti, '\n'.join(lines)))
    except Exception:
        pass
    return results


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  Verarbeitungsthread                                                     ║
# ╚══════════════════════════════════════════════════════════════════════════╝

class PDFProcessor(QThread):
    progress  = pyqtSignal(int)
    status    = pyqtSignal(str)
    finished  = pyqtSignal(str)
    autosaved = pyqtSignal(str)
    error     = pyqtSignal(str)

    def __init__(self, pdf_path: str, options: dict,
                 autosave_dir: str = ""):
        super().__init__()
        self.pdf_path     = pdf_path
        self.options      = options
        self.autosave_dir = autosave_dir
        self._stop        = False

    def stop(self):
        self._stop = True

    def _ocr_image(self, pil_img, psm: int = 3) -> str:
        try:
            return pytesseract.image_to_string(
                pil_img, config=f'--psm {psm} -l {OCR_LANG}')
        except Exception as exc:
            self.status.emit(f"OCR-Warnung: {exc}")
            return ""

    def _render_page(self, pdf_path: str, idx: int):
        try:
            imgs = convert_from_path(
                pdf_path, dpi=300,
                first_page=idx + 1, last_page=idx + 1)
            return imgs[0] if imgs else None
        except Exception as exc:
            self.status.emit(f"  Bildkonvertierung S.{idx+1}: {exc}")
            return None

    def _autosave(self, pages: list, idx: int):
        if not self.autosave_dir:
            return
        try:
            os.makedirs(self.autosave_dir, exist_ok=True)
            stem = Path(self.pdf_path).stem
            path = os.path.join(
                self.autosave_dir,
                f"{stem}_autosave_bis_s{idx+1}.txt")
            sep = "\n\n" + "═" * 60 + "\n\n"
            with open(path, 'w', encoding='utf-8') as f:
                f.write(sep.join(pages))
            self.autosaved.emit(path)
        except Exception as exc:
            self.status.emit(f"Zwischenspeicher-Warnung: {exc}")

    def run(self):
        try:
            self.status.emit(f"Öffne: {Path(self.pdf_path).name}")
            doc   = fitz.open(self.pdf_path)
            total = len(doc)
            self.status.emit(f"PDF: {total} Seite(n)")

            # Textlayer-Qualität
            sample_n = min(6, total)
            avg_q = sum(text_quality(extract_page_text(doc[pi]))
                        for pi in range(sample_n)) / sample_n
            large = total > LARGE_PDF_THRESHOLD
            self.status.emit(
                f"Textlayer-Qualität: {avg_q:.0%}  |  "
                f"{'Groß-PDF: seitenweise OCR' if large else 'Normal-Modus'}")

            # Bilder vorab (nur kleine PDFs, nur wenn OCR nötig)
            pil_cache: dict = {}
            if avg_q < 0.3 and not large:
                self.status.emit(
                    "Konvertiere PDF zu Bildern (300 DPI) …")
                for pi in range(total):
                    if self._stop:
                        break
                    self.progress.emit(int(pi / total * 15))
                    self.status.emit(
                        f"Konvertiere Seite {pi+1}/{total} …")
                    img = self._render_page(self.pdf_path, pi)
                    if img:
                        pil_cache[pi] = img
                self.status.emit(
                    f"  {len(pil_cache)} Seiten als Bilder bereit")

            # HF-Muster
            self.status.emit("Analysiere Kopf-/Fußzeilen …")
            self.progress.emit(15)
            hf_patterns: set = set()
            if self.options.get('remove_headers', True):
                hf_patterns = collect_hf_patterns(doc)
                self.status.emit(
                    f"  {len(hf_patterns)} HF-Muster erkannt")

            # pdfplumber
            plumber_doc = None
            if self.options.get('detect_tables', True):
                try:
                    plumber_doc = pdfplumber.open(self.pdf_path)
                except Exception:
                    pass

            # Seitenweise Verarbeitung
            raw_pages:   list = []
            final_pages: list = []

            for pi in range(total):
                if self._stop:
                    self.status.emit("Abgebrochen.")
                    break

                self.progress.emit(15 + int(pi / total * 70))
                self.status.emit(f"Seite {pi+1}/{total} …")

                layer_text = extract_page_text(doc[pi])
                q          = text_quality(layer_text)

                if q < 0.3:
                    self.status.emit(
                        f"  S.{pi+1}: Textlayer schwach ({q:.0%}) → OCR")
                    if large:
                        self.status.emit(
                            f"  Konvertiere S.{pi+1} zu Bild …")
                        pil_img = self._render_page(self.pdf_path, pi)
                    else:
                        pil_img = pil_cache.get(pi)
                    if pil_img:
                        ocr_txt   = self._ocr_image(pil_img)
                        page_text = (ocr_txt
                                     if text_quality(ocr_txt) > q
                                     else layer_text)
                    else:
                        page_text = layer_text
                else:
                    page_text = layer_text

                if plumber_doc:
                    try:
                        tables = extract_tables(plumber_doc.pages[pi])
                        if tables:
                            self.status.emit(
                                f"  S.{pi+1}: {len(tables)} Tabelle(n)")
                            for ti, tbl in tables:
                                page_text += (
                                    f"\n\n[TABELLE {ti}]\n"
                                    f"{tbl}\n[/TABELLE {ti}]")
                    except Exception:
                        pass

                raw_pages.append(page_text)

                if (pi + 1) % AUTOSAVE_EVERY == 0 or pi == total - 1:
                    self._autosave(raw_pages, pi)

            doc.close()
            if plumber_doc:
                plumber_doc.close()

            # Nachbearbeitung
            self.status.emit("Nachbearbeitung …")
            self.progress.emit(88)

            for page_text in raw_pages:
                if self.options.get('remove_headers', True):
                    page_text = remove_hf_lines(page_text, hf_patterns)
                if self.options.get('normalize_initials', True):
                    page_text = normalize_initials(page_text)
                page_text = fix_bullets(page_text)
                page_text = clean_text(page_text)
                if page_text.strip():
                    final_pages.append(page_text)

            sep    = "\n\n" + "═" * 60 + "\n\n"
            result = sep.join(final_pages)
            result = clean_text(result)
            # Soft-Hyphen-Artefakte an Seitengrenzen
            result = re.sub(r'\xad[ ]?\n', '', result)
            result = re.sub(r'\xad', '', result)

            self.progress.emit(100)
            self.status.emit(
                f"Fertig! {len(final_pages)} Seiten, "
                f"{len(result.split()):,} Wörter")
            self.finished.emit(result)

        except Exception as exc:
            import traceback
            self.error.emit(
                f"Fehler:\n{exc}\n\n{traceback.format_exc()}")


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║  GUI                                                                     ║
# ╚══════════════════════════════════════════════════════════════════════════╝

class PDFExtractorGUI(QMainWindow):

    def __init__(self):
        super().__init__()
        self.pdf_path      = None
        self.processor     = None
        self._autosave_dir = str(Path.home())
        self._init_ui()

    def _init_ui(self):
        self.setWindowTitle("PDF Text Extractor v3.2")
        self.setMinimumSize(960, 760)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(6)
        root.setContentsMargins(10, 10, 10, 10)

        lbl = QLabel("PDF Text Extractor  v3.2")
        lbl.setFont(QFont("Arial", 16, QFont.Bold))
        lbl.setAlignment(Qt.AlignCenter)
        root.addWidget(lbl)

        lbl2 = QLabel(
            "Textlayer-primär · OCR-Fallback (eng+deu) · "
            "Spalten-Erkennung v4 · Dropcap-Fix · Silbentrennungs-Fix")
        lbl2.setAlignment(Qt.AlignCenter)
        lbl2.setStyleSheet("color:#555; font-size:10px;")
        root.addWidget(lbl2)

        # Dateiauswahl
        grp_f = QGroupBox("PDF-Datei")
        lay_f = QHBoxLayout(grp_f)
        self.lbl_file = QLabel("Keine Datei ausgewählt")
        self.lbl_file.setStyleSheet("font-style:italic; color:#888;")
        self.btn_select = QPushButton("📂  PDF auswählen …")
        self.btn_select.setFixedWidth(190)
        self.btn_select.clicked.connect(self._select_file)
        lay_f.addWidget(self.lbl_file, 1)
        lay_f.addWidget(self.btn_select)
        root.addWidget(grp_f)

        # Optionen
        grp_o = QGroupBox("Verarbeitungsoptionen")
        lay_o = QVBoxLayout(grp_o)
        self.cb_tables   = QCheckBox(
            "Tabellen erkennen und formatieren")
        self.cb_headers  = QCheckBox(
            "Kopf- und Fußzeilen entfernen  "
            "(Schriftgröße ≤ 9 pt · Randzone · Häufigkeitsanalyse)")
        self.cb_initials = QCheckBox(
            "Initialen normalisieren  (A.B.C. → ABC)")
        self.cb_spell    = QCheckBox(
            "Silbentrennung aufheben  "
            "(Soft-Hyphen U+00AD und harte Trennstriche)")
        self.cb_autosave = QCheckBox(
            f"Zwischenspeichern alle {AUTOSAVE_EVERY} Seiten")
        for cb in (self.cb_tables, self.cb_headers, self.cb_initials,
                   self.cb_spell, self.cb_autosave):
            cb.setChecked(True)
            lay_o.addWidget(cb)

        lay_as = QHBoxLayout()
        lay_as.setContentsMargins(22, 0, 0, 0)
        self.lbl_as_path = QLabel(self._autosave_dir)
        self.lbl_as_path.setStyleSheet("color:#555; font-size:10px;")
        btn_as = QPushButton("Ordner …")
        btn_as.setFixedWidth(80)
        btn_as.clicked.connect(self._pick_autosave_dir)
        lay_as.addWidget(QLabel("Zwischenspeicher-Ordner:"))
        lay_as.addWidget(self.lbl_as_path, 1)
        lay_as.addWidget(btn_as)
        lay_o.addLayout(lay_as)
        root.addWidget(grp_o)

        # Start / Abbrechen
        lay_c = QHBoxLayout()
        self.btn_process = QPushButton("▶  Verarbeitung starten")
        self.btn_process.setEnabled(False)
        self.btn_process.setFixedHeight(36)
        self.btn_process.setStyleSheet(
            "QPushButton:enabled{background:#2a7;color:white;"
            "font-weight:bold;}"
            "QPushButton:disabled{background:#ccc;}")
        self.btn_process.clicked.connect(self._start)
        self.btn_stop = QPushButton("⏹  Abbrechen")
        self.btn_stop.setEnabled(False)
        self.btn_stop.setFixedHeight(36)
        self.btn_stop.setStyleSheet(
            "QPushButton:enabled{background:#c55;color:white;}")
        self.btn_stop.clicked.connect(self._stop)
        lay_c.addWidget(self.btn_process, 3)
        lay_c.addWidget(self.btn_stop, 1)
        root.addLayout(lay_c)

        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        root.addWidget(self.progress_bar)
        self.lbl_status = QLabel("Bereit.")
        self.lbl_status.setStyleSheet("color:#444; font-size:11px;")
        root.addWidget(self.lbl_status)

        grp_t = QGroupBox("Extrahierter Text")
        lay_t = QVBoxLayout(grp_t)
        self.txt_out = QTextEdit()
        self.txt_out.setReadOnly(True)
        self.txt_out.setFont(QFont("Courier New", 9))
        lay_t.addWidget(self.txt_out)
        root.addWidget(grp_t, 1)

        self.btn_save = QPushButton("💾  Als TXT speichern")
        self.btn_save.setEnabled(False)
        self.btn_save.clicked.connect(self._save)
        root.addWidget(self.btn_save)

    def _select_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "PDF auswählen", "",
            "PDF-Dateien (*.pdf);;Alle Dateien (*)")
        if path:
            self.pdf_path = path
            self.lbl_file.setText(Path(path).name)
            self.lbl_file.setStyleSheet("color:#222;")
            self.btn_process.setEnabled(True)
            self.txt_out.clear()
            self.btn_save.setEnabled(False)

    def _pick_autosave_dir(self):
        d = QFileDialog.getExistingDirectory(
            self, "Zwischenspeicher-Ordner", self._autosave_dir)
        if d:
            self._autosave_dir = d
            self.lbl_as_path.setText(d)

    def _start(self):
        if not self.pdf_path:
            return
        options = {
            'detect_tables':      self.cb_tables.isChecked(),
            'remove_headers':     self.cb_headers.isChecked(),
            'normalize_initials': self.cb_initials.isChecked(),
            'fix_hyphenation':    self.cb_spell.isChecked(),
        }
        autosave = (self._autosave_dir
                    if self.cb_autosave.isChecked() else "")
        self.btn_process.setEnabled(False)
        self.btn_select.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_save.setEnabled(False)
        self.progress_bar.setValue(0)
        self.txt_out.clear()
        self.processor = PDFProcessor(
            self.pdf_path, options, autosave)
        self.processor.progress.connect(self.progress_bar.setValue)
        self.processor.status.connect(self.lbl_status.setText)
        self.processor.finished.connect(self._on_finished)
        self.processor.autosaved.connect(
            lambda p: self.lbl_status.setText(
                f"Zwischenspeicher: {Path(p).name}"))
        self.processor.error.connect(self._on_error)
        self.processor.start()

    def _stop(self):
        if self.processor:
            self.processor.stop()
        self.btn_stop.setEnabled(False)
        self.lbl_status.setText("Abbruch angefordert …")

    def _on_finished(self, text: str):
        self.txt_out.setPlainText(text)
        self.btn_save.setEnabled(True)
        self.btn_process.setEnabled(True)
        self.btn_select.setEnabled(True)
        self.btn_stop.setEnabled(False)
        QMessageBox.information(
            self, "Fertig",
            f"Fertig!\n\nZeilen: {text.count(chr(10)):,}\n"
            f"Wörter: {len(text.split()):,}")

    def _on_error(self, msg: str):
        self.btn_process.setEnabled(True)
        self.btn_select.setEnabled(True)
        self.btn_stop.setEnabled(False)
        QMessageBox.critical(self, "Fehler", msg)
        self.lbl_status.setText("Fehler.")

    def _save(self):
        content = self.txt_out.toPlainText()
        if not content:
            return
        default = (Path(self.pdf_path).stem + ".txt"
                   if self.pdf_path else "output.txt")
        path, _ = QFileDialog.getSaveFileName(
            self, "Text speichern", default,
            "Textdateien (*.txt);;Alle (*)")
        if path:
            try:
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(content)
                QMessageBox.information(
                    self, "OK", f"Gespeichert:\n{path}")
            except Exception as exc:
                QMessageBox.critical(
                    self, "Fehler",
                    f"Speichern fehlgeschlagen:\n{exc}")


# ── Einstiegspunkt ────────────────────────────────────────────────────────

def main():
    try:
        ver = pytesseract.get_tesseract_version()
        print(f"Tesseract {ver}")
    except Exception:
        print("HINWEIS: Tesseract OCR nicht gefunden!")
        print("  sudo apt-get install tesseract-ocr "
              "tesseract-ocr-eng tesseract-ocr-deu")
        if input("Trotzdem fortfahren? (j/n): ").strip().lower() \
                not in ('j', 'ja', 'y', 'yes'):
            sys.exit(1)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = PDFExtractorGUI()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
