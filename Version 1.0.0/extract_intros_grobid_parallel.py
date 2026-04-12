#!/usr/bin/env python3
"""
extract_intros_grobid_parallel.py
──────────────────────────────────────────────────────────────────────────────
Parallel, robust pipeline for extracting ONLY the Introduction sections from
PDFs using GROBID (Docker), mapping in-text citations to bibliography, and
assembling a combined Markdown draft + References.

Features
- Parallel PDF processing (joblib)
- Concurrency guard for GROBID requests (--grobid-concurrency)
- Retries with linear backoff on transient HTTP errors
- Optional strict mode for Introduction detection (--strict-intro)
- Outputs:
  • introductions_index.csv
  • introductions_full.parquet (optional)
  • per_paper_md/<paper>.md
  • <md-draft> (combined assimilated introduction + references)

Install
  pip install requests lxml pandas rapidfuzz scikit-learn joblib tqdm
  # Optional:
  pip install pyarrow                # Parquet
  pip install sentence-transformers  # better assimilation ranking

Run GROBID (example)
  docker run --rm -it -p 8070:8070 -p 8071:8071 lfoppiano/grobid:0.8.0
"""
import argparse
import csv
import datetime
import io
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from io import StringIO
from typing import Dict, List, Optional, Tuple

import fitz  # PyMuPDF
import pandas as pd
import pytesseract
import requests
from joblib import Parallel, delayed
from lxml import etree
from pdfminer.high_level import extract_text as _et
from pdfminer.high_level import extract_text_to_fp
from pdfminer.layout import LAParams
from PIL import Image, ImageOps
from rapidfuzz import fuzz
from rapidfuzz import process as rprocess
from tqdm.auto import tqdm

from Archive.build_folder_drafts_2 import list_section_heads
from server_manager import (ensure_server_running, parse_host_port_from_url,
                            setup_server_cleanup)

# inside main(), before discovering PDFs
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


# --------------------------- Globals ---------------------------

TEI_NS = {"tei": "http://www.tei-c.org/ns/1.0"}
_XML_PARSER = etree.XMLParser(recover=True, huge_tree=True)
_CITE_KEY = re.compile(r"[A-Za-z0-9:_\-]+")

# Variants allowed when NOT in strict mode
INTRO_NAMES = {
    "introduction",
    "introduction and motivation",
    "motivation and introduction",
    "introductory remarks",
    "overview",
    "background and introduction",
    "preliminaries and introduction",
    "introduction and background",
}

# common next-section cues (used by fallback if needed)
NEXT_SECTION_HINTS = {
    "related work","literature review","background","preliminaries",
    "method","methods","approach","materials","experiments",
    "results","evaluation","discussion","conclusion","conclusions"
}

# ── NEW/UPDATED: much stricter email regex; keep existing patterns; add a few IEEE boilerplates
_EMAIL_RE = r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"

_NOISE_PATTERNS = [
    r"^this article has been accepted.*$",           # IEEE preprint banner
    r"^manuscript (received|submitted).*$",          # submission history
    r"^digital object identifier\b.*$",              # DOI line
    r"^©.*$", r"^copyright.*$", r"^cc by.*$",
    _EMAIL_RE,                                       # <-- updated from .+@.+\..+$
    r"^\(?corresponding author[:\)].*$",
    r"^associate editor.*$", r"^editor[’']?s note.*$",
    r"^index terms\s*[\-—:].*$", r"^keywords\s*[\-—:].*$",
    r"^preprint.*$", r"^arxiv.*$",
    r".*\bdoi[:\s].*$",                              # sometimes appears without “Digital Object Identifier”
    r".*\bdownloaded on\b.*$",                      # IEEE Xplore footer lines
    r".*\borcid\.org\b.*$",                         # ORCID lines in header/footer
    r"^more info about this article:.*$",   # NDT.net footer line
]
_NOISE_RE = re.compile("|".join([f"(?:{p})" for p in _NOISE_PATTERNS]), flags=re.I)

# Headings that mark the start of the next section (line-start, may be numbered or roman)
_NEXT_SECTION_TERMS = (
    r"(related work|literature review|background|preliminaries|"
    r"method|methods|methodology|approach|materials|materials and methods|"
    r"data and methods|methods and materials|experiments?|experimental( setup)?|"
    r"results?|evaluation|discussion|conclusion|conclusions)"
)

# Require punctuation and a space after the numbering, and require a known section keyword next
_NEXT_SECTION_RE = re.compile(
    rf"(?im)^\s*(?:\d+(?:\.\d+)*[.)]\s+|[IVXLCDM]+[.)]\s+){_NEXT_SECTION_TERMS}\b"
)

# Some publishers stick 'Keywords' or 'Index Terms' blocks near the start/end
_KEYWORDS_RE = re.compile(r"(?im)^\s*(?:keywords?|index\s*terms?)\s*[-—:]\s*")

_NUMONLY_HEAD_RE = re.compile(r"^\s*\d+(?:\.\d+)*[.)]?\s*$")

# Semaphore to limit concurrent GROBID requests (set in main)
_GROBID_SEM: Optional[threading.Semaphore] = None


# --------------------------- Helpers ---------------------------
def _now():
    return datetime.datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")

def _prune_trailing_dataset_tail(text: str) -> str:
    """
    In the *last* paragraph only, drop the φ-net/dataset tail (PEER Hub ImageNet,
    φ-net, Gao et al., or a trailing URL). Keeps any earlier sentence(s) in
    that paragraph, e.g., “to enhance DL model performance …”.
    """
    if not text:
        return text
    paras = text.split("\n\n")
    if not paras:
        return text
    last = paras[-1]

    # find the earliest cue to start pruning within the last paragraph
    cues = [
        r"https?://\S+",
        r"\bpeer\s+hub\s+imagenet\b",
        r"\b𝜙[-\s]?net\b",     # italic phi variant
        r"\bφ[-\s]?net\b",      # normal phi variant
        r"gao et al\.",         # very specific to this case; safe & early
    ]
    hits = []
    for pat in cues:
        m = re.search(pat, last, flags=re.I)
        if m:
            hits.append(m.start())
    if not hits:
        return text

    cut = min(hits)
    kept = last[:cut].rstrip(" ,;:")
    if kept.strip():
        paras[-1] = kept
    else:
        paras = paras[:-1]
    return "\n\n".join(paras)

def _is_numonly_head(txt: str) -> bool:
    return bool(_NUMONLY_HEAD_RE.match((txt or "").strip()))

def _is_isolated_titlecase_head(line: str) -> bool:
    """
    True for clean, unnumbered, Title-Case heads like 'Definition Using Time'.
    Guarded to avoid wrapped-sentence fragments like 'These key ...'.
    """
    t = (line or "").strip()
    if not (6 <= len(t) <= 80):                 # sensible length
        return False
    if any(ch.isdigit() for ch in t):           # no digits
        return False
    if t.endswith(('.', ',', ':', ';', '!', '?', ')', ']')):  # not sentence-like
        return False
    words = t.split()
    if not (2 <= len(words) <= 8):              # 2–8 tokens
        return False

    # avoid common wrapped-sentence starters (prevents the Jung case)
    bad_starts = {"this","these","those","the","a","an","our","we","being"}
    if words[0].lower() in bad_starts:
        return False

    # require at least 2 Title-Case content words (not articles/preps)
    small = {"of","and","or","in","on","for","to","with","using","by","via","from","over","under","the","a","an"}
    core = sum(1 for w in words if w[:1].isupper() and w[1:].islower() and w.lower() not in small)
    return core >= 2


def _find_isolated_titlecase_head_offset(s: str) -> int:
    """
    Scan paragraph blocks separated by blank lines (no look-behinds).
    Return the byte offset where an isolated Title-Case head begins,
    or -1 if none found.
    """
    if not s:
        return -1
    # Find blocks that are between blank lines: (^|blankline) (line) (?=blankline|$)
    for m in re.finditer(r'(?:^|\n\s*\n)([^\n]{5,80})(?=\n\s*\n|$)', s, flags=re.M):
        start = m.start(1)       # start of the candidate line
        cand  = m.group(1).strip()
        if _is_isolated_titlecase_head(cand):
            return start
    return -1

def _trim_at_next_section(text: str) -> str:
    if not text:
        return text

    # 1) existing numbered/keyword sections
    m_numkw = _NEXT_SECTION_RE.search(text)

    # 2) literal-first stop for Blum-style heads (fast, zero-regression)
    idx = text.find("\n\nDefinition Using ")
    if idx != -1:
        cut_lit = idx + 2  # start of the heading line
    else:
        cut_lit = None

    # 3) generic isolated Title-Case head (2–8 words), no look-behinds
    cut_iso = None
    for m in re.finditer(r'(?:^|\n\s*\n)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,7})\s*(?=\n\s*\n|$)', text):
        cand = m.group(1)
        # avoid wrapped sentences (These/This/The/Being/We/Our)
        if cand.split()[0].lower() in {"this","these","those","the","a","an","our","we","being"}:
            continue
        cut_iso = m.start(1)  # cut before the isolated head line
        break

    # choose earliest cut among the three candidates
    cuts = [c for c in [
        (m_numkw.start() if m_numkw else None),
        cut_lit,
        cut_iso
    ] if c is not None]

    if not cuts:
        return text
    return text[:min(cuts)].rstrip()


def _drop_keywords_block(text: str) -> str:
    if not text:
        return text
    m = _KEYWORDS_RE.search(text)
    return text[:m.start()].rstrip() if m else text


def clean_intro_text(text: str) -> str:
    # NEW: normalize odd whitespace / bullets that sneak past regex anchors
    text = (text or "").replace("\u00A0", " ").replace("\ufeff", "")
    text = re.sub(r"[»•]+", " ", text)

    # existing light scrub (keep your current lines here) …
    text = re.sub(r"(?im)\s*[-–—]?\s*\*?\s*correspond(?:ence|ing)\s+author\.?\s*", " ", text)
    text = re.sub(
        r"Copyright ©?\d{4}.*?(Academic Press|Elsevier|Springer|Wiley).*?ISBN[^\n]+",
        " ", text, flags=re.I,
    )
    # (keep your existing "60 FRED S. ROBERTS" special-case if you want)
    text = re.sub(r"(?m)^\s*\d+\s+FRED S\. ROBERTS\b[^\S\r\n]*", "", text)

    lines = [l.strip() for l in text.splitlines()]
    keep = []
    for l in lines:
        if not l:
            continue
        
        # NEW: drop running headers like "60 Brown and Lowe" / "Brown & Lowe"
        if re.match(
            r'^\s*\d*\s*'                           # optional leading page number
            r'[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+'    # first name (1–N capitalized tokens)
            r'(?:and|&)\s+'                         # connector
            r'[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s*$',  # second name (1–N capitalized tokens)
            l
        ):
            continue

        # FIX: strip Blum's running header even when it’s glued to sentence text
        # e.g., "Transformation for Extracting Descriptors of Shape 363 of shape? A primary reason is ..."
        m = re.match(
            r'(?i)^\s*transformation\s+for\s+extracting\s+.*?\bdescriptors\s+of\s+shape\b\s*\d{0,4}\s*(.*)$',
            l,
        )
        if m:
            tail = (m.group(1) or "").strip()
            if tail:
                # attach tail to the previous kept paragraph if present; else keep as its own line
                if keep:
                    keep[-1] = (keep[-1].rstrip() + " " + tail).strip()
                else:
                    keep.append(tail)
            continue

        # also drop page-footer like "364 Blum" (keep only if it’s real content, which it isn’t here)
        if re.match(r'^\s*\d{1,4}\s+blum\b.*$', l, flags=re.I):
            continue

        # ➊ Drop the stray title fragment line: "; and Its Applications to CG"
        if re.match(r'(?i)^\s*[;:,\-–—]?\s*and\s+its\s+applications\s+to\s+cg\s*$', l):
            continue

        # ➋ Drop ISSN footer lines (e.g., "ISSN0882-1666/91/0011-0082$7.50/0 © 1991 …")
        if re.match(r'(?i)^\s*issn[ -]?\d{4}-\d{3,4}\b', l):
            continue

        # ➌ Drop standalone figure/table captions (even with leading junk)
        if re.match(r'(?i)^[\s\W]*(?:fig(?:ure)?|table)\s*\d+[:.)]\s', l):
            continue

        # NEW: kill subfigure labels "(a) Foo", "(b) Bar", etc.
        if re.match(r"(?i)^\(?[a-h]\)\s+\S", l):
            continue

        # NEW: harden figure/table caption removal even with leading junk
        if re.match(r'(?im)^[\s\W]*(?:fig(?:ure)?|table)\s*\d+[:.)].*$', l):
            continue
        
        # NEW: drop stray figure captions like "Fig. 1. China and porcelain."
        if re.match(r'(?i)^\s*fig\.?\s*\d+[\s.:]+\S+', l):
            continue

        # NEW: drop affiliation fragments and "Nonmember" lines
        if re.search(r'(?i)\bnonmember\b', l):
            continue
        # short affiliation tails like "niversity, Morioka, Japan 020" / "… 989-31"
        if (len(l) <= 60 and
            re.search(r'(?i)\b(univ(?:ersity)?|college|institute|technology|dept|department|laboratory|academy|faculty)\b', l) and
            re.search(r'(?i)\b(japan|usa|uk|sendai|morioka)\b', l)):
            continue
        # postal-codey tails alone at end of address
        if re.search(r'\b\d{3,5}(?:-\d{2,5})?\s*$', l):
            continue

        # existing: your general noise filter (kept, but make sure it runs after the new drops)
        if _NOISE_RE.search(l):
            continue

        # existing: drop ALL-CAPS header lines (kept)
        if (re.match(r"^\s*\d+\s+[A-Z][A-Z .,'-]*\s*$", l)
                and not re.search(r"[a-z]", l)
                and not re.search(r"\b(INTRODUCTION|ABSTRACT|REFERENCES|ACKNOWLEDG?MENTS?|CONCLUSIONS?)\b", l)):
            continue

        if len(l) < 8 and not re.search(r"[A-Za-z]{3,}", l):
            continue

        keep.append(l)

    out = "\n\n".join(keep).strip()

    # Drop any standalone figure/table captions (handles plain and odd punctuation/whitespace)
    out = re.sub(
        r'(?ims)^(?:\s*\([a-h]\)\s+\S.*\n){0,4}\s*'   # up to 4 subfigure lines (a)...(d) above
        r'(?:fig(?:ure)?|table)\s*\d+\s*[:.)]?\s+\S.*?'  # the actual "Figure/Table N ..." caption line
        r'(?=\n\s*\n|$)',                              # stop at the next blank line (paragraph end)
        '',
        out
    )


    # existing tail scrubs (kept)
    out = re.sub(r"^(?:preprint|accepted|manuscript|copyright).{0,120}\.\s*", "", out, flags=re.I)

    # existing: caption lines (kept as safety; hardened above already)
    # out = re.sub(r'(?im)^(?:fig(?:ure)?|table)\s*\d+[:.)].*$', '', out)

    # >>> ADD — hard stop at the first isolated Title-Case head
    # If an unnumbered section head (e.g., "Definition Using Time") is present,
    # CUT the intro *before* that head so none of its body leaks in.
    m = re.search(
        r'(?:^|\n\s*\n)([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,7})\s*(?=\n\s*\n|$)',
        out, flags=re.M
    )
    if m:
        head = m.group(1)
        banned = {"this","these","those","the","a","an","our","we","being"}
        if head.split()[0].lower() not in banned:
            out = out[:m.start(1)].rstrip()
    # <<< END ADD

    # existing: collapse empties
    out = re.sub(r'\n{3,}', '\n\n', out)
    
    # >>> ADD: repair broken paragraphs from OCR (Blum case)
    paras = [p.strip() for p in out.split("\n\n") if p.strip()]
    paras = _stitch_run_on_paragraphs(paras)
    out = "\n\n".join(paras)
    # <<< END ADD
    
    # --- FIX: repair broken paragraphs from OCR (Blum case) ---
    # Join lines that are separated by single newlines but not true paragraph breaks
    out = re.sub(r'(?<!\n)\n(?!\n)', ' ', out)
    # Collapse multiple spaces
    out = re.sub(r' {2,}', ' ', out)
    
    return out

def norm_bib_id(s: str) -> str:
    """Normalize TEI xml:id and ref targets to a stable lowercase key."""
    if not s:
        return ""
    s = s.strip().lstrip("#")
    # keep only id-ish chars
    m = _CITE_KEY.search(s)
    s = m.group(0) if m else s
    return s.lower()

def collect_cite_ids_anywhere(node) -> List[str]:
    """Collect citation ids from any <ref ... @target> (not just type='bibr')."""
    out = []
    for r in node.xpath(".//*[local-name()='ref' and @target]"):
        tgt = norm_bib_id(r.get("target"))
        if tgt:
            out.append(tgt)
    return sorted(set(out))

def norm_head(text: str) -> str:
    txt = (text or "").strip()

    # collapse whitespace inside the head first
    txt = re.sub(r"\s+", " ", txt)

    # collapse LETTER-SPACED tokens, e.g. "I N T R O D U C T I O N" → "INTRODUCTION"
    # (any word composed of single letters separated by spaces)
    txt = re.sub(r"\b(?:[A-Za-z]\s+){2,}[A-Za-z]\b",
                 lambda m: m.group(0).replace(" ", ""),
                 txt)

    # remove in-word hyphenation (Intro-duction → Introduction; includes Unicode hyphens)
    txt = re.sub(r"(?<=\w)[\-\u2010-\u2015](?=\w)", "", txt)

    # strip leading numbering: "1.", "1.2.3)", "(A)", "I.", "II)"
    txt = re.sub( r"^\s*(?:\d+(?:\.\d+)*[.)]\s+|\(?[A-Z]\)\s+|[IVXLCDM]+[.)]\s+)", "", txt, flags=re.I, )

    # drop pipes/dashes/colons some publishers put around heads
    txt = re.sub(r"[|\u2013\u2014:]+", " ", txt)

    # final tidy
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt.lower()

# ---------- PDF intro fallback (IEEE-safe) ----------
def _collapse_letterspaced(s: str) -> str:
    # turn "I N T R O D U C T I O N" → "INTRODUCTION"
    return re.sub(r"\b(?:[A-Za-z]\s+){2,}[A-Za-z]\b",
                  lambda m: m.group(0).replace(" ", ""), s)

def _bibl_order_map(tei_root) -> dict[int, str]:
    """Map numeric citation [1]..[N] to TEI listBibl xml:ids (b0,b1,...) by order."""
    ids = []
    for b in _xp(tei_root, "//*[local-name()='listBibl']/*[local-name()='biblStruct']"):
        bid = b.get("{http://www.w3.org/XML/1998/namespace}id") or b.get("xml:id") or b.get("id")
        if bid:
            ids.append(norm_bib_id(bid))
    return {i + 1: ids[i] for i in range(len(ids))}

def _map_numeric_cites_to_ids(text: str, tei_root) -> str:
    """Replace [1,2–4] → [@b0; @b1; @b2; @b3] using listBibl order."""
    m = _bibl_order_map(tei_root) if tei_root is not None else {}
    if not m:
        return text

    def expand(seq: str) -> list[int]:
        nums = []
        for part in re.split(r"\s*,\s*", seq):
            if re.search(r"[-–]", part):
                a, b = re.split(r"[-–]", part, 1)
                try:
                    a, b = int(a), int(b)
                    if a <= b:
                        nums.extend(range(a, b + 1))
                except:  # keep minimal
                    pass
            else:
                try:
                    nums.append(int(part))
                except:
                    pass
        return nums

    def repl(mo):
        seq = expand(mo.group(1))
        ids = [m.get(n) for n in seq if m.get(n)]
        return "[" + "; ".join(f"@{i}" for i in ids) + "]" if ids else mo.group(0)

    return re.sub(r"\[(\d+(?:\s*[-–]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–]\s*\d+)?)*)\]", repl, text)

def _reflow_pdf_paragraphs(s: str) -> str:
    """
    Reconstruct paragraphs from PDF text:
      - keep blank lines as paragraph breaks
      - join single line breaks into spaces
      - collapse justification spaces
      - keep double newlines as '\n\n'
    """
    if not s:
        return s
    s = s.replace("\r", "")
    # preserve paragraph breaks with a sentinel
    PARA = "\uF0F0"  # private-use char unlikely to appear
    s = re.sub(r"[ \t]*\n[ \t]*\n[ \t]*", PARA, s)  # 2+ NLs -> sentinel
    # join single line breaks inside a paragraph
    s = re.sub(r"[ \t]*\n[ \t]*", " ", s)
    # collapse leftover multiple spaces from PDF justification
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = s.strip()
    # restore paragraph breaks
    s = s.replace(PARA, "\n\n")
    return s

def _unwrap_container_div(div):
    """
    If `div` is just a container (has child <div> sections) and almost no
    direct paragraph text, return its first child <div> (the first section).
    Otherwise, return it unchanged.
    """
    if div is None:
        return None
    kids = div.xpath("./*[local-name()='div']")
    if not kids:
        return div

    # how much direct text lives here (only direct <p>, not nested sections)?
    direct_ps = div.xpath("./*[local-name()='p']")
    direct_txt = " ".join(" ".join(p.itertext()).strip() for p in direct_ps).strip()

    # container heuristic: many child sections, little direct text
    if len(kids) >= 1 and len(direct_txt) < 120:
        return kids[0]
    return div

def _looks_jammed(s: str) -> bool:
    """Return True if text is likely jammed (no spaces between words)."""
    if not s:
        return False
    # long alpha runs are a strong signal
    if re.search(r"[A-Za-z]{30,}", s):
        # if we also have very few spaces relative to letters, consider jammed
        letters = len(re.findall(r"[A-Za-z]", s))
        spaces  = s.count(" ")
        return (letters >= 400) and (spaces / max(1, letters) < 0.03)
    return False

# place near other small helpers (e.g., under norm_bib_id / _CITE_KEY)
def extract_cite_ids_from_md(md: str) -> list[str]:
    """Return unique cite ids from pandoc-style cites, including multi-cites like [@b0; @b1]."""
    ids = []
    if not md:
        return ids
    for grp in re.findall(r"\[@([^\]]+)\]", md):
        for tok in re.split(r"[;,\s]+", grp):
            tok = tok.strip().lstrip("@#")
            if not tok:
                continue
            m = _CITE_KEY.match(tok)  # same allowed charset you already use
            if m:
                ids.append(m.group(0).lower())
    return sorted(set(ids))

def extract_intro_from_pdf(pdf_path: str, tei_root=None) -> str:
    """
    Hard fallback when TEI lacks an Introduction: slice PDF text between INTRODUCTION
    and the next section. Handles image-only PDFs via on-the-fly OCR (if available).
    Adds debug logging/printing of OCR output head.
    """
    # ---------- tiny local helpers ----------
    def _has_any_embedded_text(path, pages=2) -> bool:
        try:            
            d = fitz.open(path)
            ok = any(d.load_page(i).get_text("text").strip()
                     for i in range(min(pages, d.page_count)))
            d.close()
            return ok
        except Exception:
            return False

    def _try_ocr(path) -> str:
        """
        OCR the PDF with a layout-savvy path first (ocrmypdf), then per-page fallback.
        Returns "" if OCR unavailable. Prints debug head.
        """
        # Ensure Tesseract is found on Windows if not on PATH
        if not shutil.which("tesseract"):
            win_guess = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
            if os.name == "nt" and os.path.exists(win_guess):
                pytesseract.pytesseract.tesseract_cmd = win_guess

        # --- Path A: ocrmypdf (best when available) ---
        if shutil.which("ocrmypdf"):
            tmp_pdf = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf").name
            try:
                # --skip-text so we force OCR on image-only, with deskew & rotate
                cmd = [
                    "ocrmypdf", "--skip-text", "--rotate-pages", "--deskew",
                    "-l", "eng", "--optimize", "0", "--fast-web-view", "0",
                    "--quiet", path, tmp_pdf
                ]
                subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                # now extract text from OCRed PDF using pdftotext -layout if present, else PyMuPDF
                if shutil.which("pdftotext"):
                    cp = subprocess.run(["pdftotext", "-layout", "-q", tmp_pdf, "-"],
                                        check=True, capture_output=True)
                    txt = cp.stdout.decode("utf-8", errors="ignore")
                else:
                    doc2 = fitz.open(tmp_pdf)
                    txt = "\n".join(page.get_text("text") for page in doc2)
                    doc2.close()
                head = txt[:300]
                logging.info(f"[OCR-A ocrmypdf] {pathlib.Path(path).name}: got {len(txt)} chars; head:\n{head!r}")
                print(f"[OCR-A DEBUG] {path} ->\n{head!r}\n{'-'*60}", flush=True)
                if len(txt) > 400:   # good enough to try slicing
                    return txt
            except Exception as e:
                logging.info(f"[OCR-A ocrmypdf] failed: {e!r}")
            finally:
                try: os.remove(tmp_pdf)
                except Exception: pass

        # --- Path B: direct per-page OCR with column split ---
        try:
            doc = fitz.open(path)
        except Exception as e:
            logging.info(f"[OCR-B] Could not open PDF: {e!r}")
            return ""

        ocr_pages = []
        try:
            zoom = 300.0 / 72.0  # ~300 DPI
            mat = fitz.Matrix(zoom, zoom)
            for page in doc:
                w, h = page.rect.width, page.rect.height

                def _ocr_clip(rect):
                    pix = page.get_pixmap(matrix=mat, clip=rect, alpha=False)
                    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
                    img = ImageOps.autocontrast(img)
                    # Prefer psm 4 (block with columns); fallback to 6 (single uniform block)
                    text = pytesseract.image_to_string(img, config="--oem 3 --psm 4", lang="eng")
                    if len(text) < 60:
                        text = pytesseract.image_to_string(img, config="--oem 3 --psm 6", lang="eng")
                    return text or ""

                # naive 2-column split (works well for scanned journals)
                mid = w / 2.0
                gutter = min(18, w * 0.02)  # small gap to avoid slicing letters
                left_rect  = fitz.Rect(0, 0,           mid - gutter/2, h)
                right_rect = fitz.Rect(mid + gutter/2, 0, w,           h)

                left_txt  = _ocr_clip(left_rect)
                right_txt = _ocr_clip(right_rect)
                page_txt  = (left_txt + "\n\n" + right_txt).strip()

                # if the page is clearly single-column (e.g., left blank), OCR whole page
                if len(page_txt) < 120:
                    full_rect = fitz.Rect(0, 0, w, h)
                    page_txt = _ocr_clip(full_rect).strip()

                ocr_pages.append(page_txt)
        finally:
            doc.close()

        full_txt = "\n\n".join(ocr_pages)
        head = full_txt[:300]
        logging.info(f"[OCR-B columns] {pathlib.Path(path).name}: got {len(full_txt)} chars; head:\n{head!r}")
        print(f"[OCR-B DEBUG] {path} ->\n{head!r}\n{'-'*60}", flush=True)
        return full_txt


    # ---------- 1) Gather raw text candidates (non-OCR) ----------
    raw_candidates = []

    # 1a) pdftotext -layout
    try:
        if shutil.which("pdftotext"):
            cp = subprocess.run(["pdftotext", "-layout", "-q", pdf_path, "-"],
                                check=True, capture_output=True)
            raw_candidates.append(("pdftotext", cp.stdout.decode("utf-8", errors="ignore")))
    except Exception:
        pass

    # 1b) PyMuPDF text
    try:
        doc = fitz.open(pdf_path)
        raw_fitz_parts = [page.get_text("text") for page in doc]
        doc.close()
        raw_candidates.append(("fitz", "\n".join(raw_fitz_parts)))
    except Exception:
        pass

    # 1c) pdfminer.six (tuned + default fallback)
    try:
        buf = StringIO()
        laparams = LAParams(char_margin=2.0, word_margin=0.6, line_margin=0.5, all_texts=True)
        with open(pdf_path, "rb") as fh:
            extract_text_to_fp(fh, buf, laparams=laparams, output_type="text", codec="utf-8")
        raw_candidates.append(("pdfminer_laparams", buf.getvalue()))
    except Exception:
        try:
            raw_candidates.append(("pdfminer_default", _et(pdf_path) or ""))
        except Exception:
            pass

    # 2) Pick best candidate (prefer first non-jammed; else longest)
    best = ""
    for name, txt in raw_candidates:
        if txt and not _looks_jammed(txt):
            best = txt
            break
    if not best:
        best = max((t for _, t in raw_candidates if t), key=len, default="")

    # 3) Decide if we must OCR (image-only or weak/missing INTRODUCTION)
    image_only = not _has_any_embedded_text(pdf_path, pages=2)
    need_ocr = image_only or (not best) or (len(best) < 200) or (not re.search(r'(?im)\bINTRODUCTION\b', best))
    if need_ocr:
        logging.info(f"[OCR] Triggered (image_only={image_only}, best_len={len(best) if best else 0}) for {pathlib.Path(pdf_path).name}")
        ocr_txt = _try_ocr(pdf_path)
        if ocr_txt and (len(ocr_txt) > len(best)):
            best = ocr_txt

    if not best:
        logging.info(f"[PDF FALLBACK] No text extracted at all for {pathlib.Path(pdf_path).name}")
        return ""

    # ---------- 4) Normalize raw text ----------
    s = best.replace("-\n", "").replace("\r", "")
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{2,}", "\n\n", s)
    s = _collapse_letterspaced(s)

    # ---------- 5) Find INTRO start (robust + OCR-tolerant) ----------
    # Prefer a non-ToC occurrence if multiple "Introduction" heads exist.
    HEAD_RE = re.compile(
        r'(?im)^\s*(?:[IVXLCDM]+\s*[.)]?\s*)?'
        r'(?:1\s*[.)]?\s*)?'
        r'(?:intro.{0,6}tion)\s*$'   # tolerant to minor OCR splits (e.g., lntro duction)
    )

    def _is_toc_context(s: str, pos: int) -> bool:
        """True if the match at pos is inside/near a Table of Contents."""
        window_after = s[pos:pos + 240]
        window_before = s[max(0, pos - 400):pos]
        # dot leaders like ". . . . .  1" or "..... 12"
        dot_leaders = bool(re.search(r'\.\s*\.\s*\.(?:.*\d{1,3})?$', window_after, flags=re.M))
        near_toc = "table of contents" in window_before.lower()
        # also treat lines with long runs of dots then a page number as ToC
        page_dots = bool(re.search(r'(?m)^[^.]*\.\s*\.\s*\.{1,}.*\b\d{1,3}\s*$', window_after))
        return dot_leaders or page_dots or near_toc

    m_start = None
    for m in HEAD_RE.finditer(s):
        if not _is_toc_context(s, m.start()):
            m_start = m
            break

    if not m_start:
        # keep your original sequence as last resort
        m_start = re.search(r'(?im)^\s*[IVXLCDM]+\s*[.)]?\s*INTRODUCTION\b', s) \
              or re.search(r'(?im)^\s*INTRODUCTION\s*$', s) \
              or re.search(r'(?im)^\s*1\s*[.)]?\s*Introduction\b', s) \
              or re.search(r'(?im)^\s*(?:\d+\s*[.)]?\s*)?intro.{0,6}tion\b', s)

    if not m_start:
        # last-resort line-wise scan for noisy headers
        lines = [ln.strip() for ln in s.splitlines() if ln.strip()]

        def is_intro_line(ln: str) -> bool:
            t = _collapse_letterspaced(ln)
            t = re.sub(r"\s+", " ", t)
            return re.match(r'(?i)^(?:\(?[IVXLCDM]+\)?[.)]?\s*|\d+\s*[.)]?\s*)?intro.{0,6}tion\s*$', t) is not None

        try:
            i = next(idx for idx, ln in enumerate(lines[:300]) if is_intro_line(ln))
        except StopIteration:
            # --- FINAL SAFETY NET ---
            # No intro header in OCR text? Take the first substantive block after the front-matter.
            # Heuristics: skip top ~40 lines (venue/title/credits), then take 1–2 paragraphs
            # until the next section-like heading.
            def _looks_head(ln: str) -> bool:
                return bool(re.match(r'(?i)^\s*(?:[IVXLCDM]{1,4}\s*[.)]|\d+(?:\.\d+)*\s*[.)]?)\s+[A-Z]', ln))

            start = min(len(lines), 40)  # skip likely front-matter
            k = start
            while k < len(lines) and len(lines[k]) < 40:
                k += 1  # hop over short captiony lines

            block_lines = []
            while k < len(lines) and not _looks_head(lines[k]):
                block_lines.append(lines[k])
                # modest cap to avoid swallowing Section 2 if pages have no headings
                if sum(len(x) for x in block_lines) > 1800:
                    break
                k += 1

            block = "\n".join(block_lines).strip()
            block = _reflow_pdf_paragraphs(block)
            block = clean_intro_text(_drop_keywords_block(block))
            block = _map_numeric_cites_to_ids(block, tei_root)

            if len(block) >= 300:   # only accept if it looks substantial
                return block

            # if still too small, give up as before
            return ""

        # collect until next major head
        def is_next_head(ln: str) -> bool:
            if re.match(r'(?i)^\s*(?:[IVXLCDM]{1,4}\s*[.)]|\d+(?:\.\d+)*\s*[.)]?)\s+[A-Z]', ln):
                return True
            return re.match(
                r'(?i)^\s*(related work|literature review|background|preliminaries|materials|methods?|experiments?|results?|evaluation|discussion|conclusion[s]?)\b',
                ln) is not None

        j = i + 1
        while j < len(lines) and not is_next_head(lines[j]):
            j += 1

        body = "\n".join(lines[i + 1:j])
        body = _reflow_pdf_paragraphs(body)
        # scrub & tidy (as in your original)
        body = re.sub(r"(?im)^\s*keywords?:.*$", "", body)
        body = re.sub(r"(?i)information\s*&\s*communication\s*technologies", "", body)
        body = re.sub(r"(?i)More info about this article:\s*\S+", "", body)
        body = re.sub(r"(?i)https?://doi\.org/\S+", "", body)
        body = re.sub(
            r"(?i)\b\d{1,2}(?:st|nd|rd|th)\s+Conference on Industrial Computed Tomography\b.*?(?:www\.ict-conference\.com/\d{4})",
            "", body)
        body = re.sub(r"(?i)\bwww\.ict-conference\.com/\d{4}\b", "", body)
        body = re.sub(r"[ ]{2,}", " ", body)
        body = re.sub(r"(?m)\s\d{1,2}\s*(?=\n)", " ", body)
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        body = clean_intro_text(_drop_keywords_block(body))
        body = _map_numeric_cites_to_ids(body, tei_root)
        return body

    # ---------- 6) We have a start offset; find the end ----------
    tail = s[m_start.end():]

    m_end_num = re.search(
        r'(?m)^\s*(?:[IVXLCDM]{2,}\s*[.)]?|[2-9](?:\.\d+)*\s*[.)]?)\s+[A-Z]', tail
    )
    NEXT_TERMS = (
        r'(?:related work|literature review|background|preliminaries|'
        r'materials(?: and methods)?|methods(?: and materials)?|'
        r'experiments?|results?|evaluation|discussion|conclusion|conclusions)\b'
    )
    m_end_term = re.search(r'(?im)^\s*(?:[2-9](?:\.\d+)*\s*[.)]?\s+)?' + NEXT_TERMS, tail)

    # --- Existing candidates ---
    # existing calculation of `end` from m_end_num / m_end_term ...
    candidates = [m for m in (m_end_num, m_end_term) if m]
    end = min(m.start() for m in candidates) if candidates else len(tail)

    # NEW: cut at first isolated Title-Case head (e.g., 'Definition Using Time')
    if end == len(tail):
        off = _find_isolated_titlecase_head_offset(tail)
        if off != -1:
            end = off
                
    m_end_kw = re.search(r'(?im)^\s*(keywords?|index\s*terms?)\s*[-—:]', tail)
    if m_end_kw:
        end = min(end, m_end_kw.start())

    body = tail[:end]
    body = _reflow_pdf_paragraphs(body)

    # ---------- 7) Scrub & tidy (your original) ----------
    body = re.sub(r"(?im)^\s*keywords?:.*$", "", body)
    body = re.sub(r"(?i)information\s*&\s*communication\s*technologies", "", body)
    body = re.sub(r"(?i)More info about this article:\s*\S+", "", body)
    body = re.sub(r"(?i)https?://doi\.org/\S+", "", body)
    body = re.sub(
        r"(?i)\b\d{1,2}(?:st|nd|rd|th)\s+Conference on Industrial Computed Tomography\b.*?(?:www\.ict-conference\.com/\d{4})",
        "", body)
    body = re.sub(r"(?i)\bwww\.ict-conference\.com/\d{4}\b", "", body)
    body = re.sub(r"[ ]{2,}", " ", body)
    body = re.sub(r"(?m)\s\d{1,2}\s*(?=\n)", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()

    body = clean_intro_text(body)
    body = _map_numeric_cites_to_ids(body, tei_root)
    return body

def find_intro_div(tei_root, strict: bool = False):
    """
    Find the Introduction div:
      - search ONLY top-level body divs (children of <body>)
      - accept exact 'introduction' or headings that START with 'introduction'
      - allow curated variants in INTRO_NAMES when not strict
      - no 'contains' match (prevents 'Crack Introduction', etc.)
    """
    top_divs = _xp(tei_root, "//*[local-name()='body']/*[local-name()='div']")
    if not top_divs:
        return None

    def head_text(d) -> str:
        h = _xp(d, "./*[local-name()='head']")
        return norm_head("".join(h[0].itertext()) if h else "")

    # Pass 1: exact/prefix match ('introduction', 'introduction ...')
    for d in top_divs:
        h = head_text(d)
        if h == "introduction" or h.startswith("introduction "):
            return d
        
        if h.endswith("ntroduction"):  # guard against rare header quirks
            return d

    # Pass 2: curated variants (non-strict only)
    if not strict:
        for d in top_divs:
            h = head_text(d)
            if h in INTRO_NAMES:
                return d

        # Pass 3 (very light): if any top-level head starts with 'introduction' after cleanup
        for d in top_divs:
            h = head_text(d)
            if re.match(r"^introduction\b", h):
                return d

    return None


def fallback_intro_div(tei_root):
    """
    No explicit Introduction?
    → Choose the first substantive TOP-LEVEL <div> (>=300 chars)
      that appears before classic next sections.
    """
    divs = _xp(tei_root, "//*[local-name()='body']/*[local-name()='div']")
    if not divs:
        return None

    cand = []
    for div in divs:
        head = _xp(div, "./*[local-name()='head']")
        htext = norm_head("".join(head[0].itertext()) if head else "")
        txt = re.sub(r"\s+", " ", "".join(div.itertext())).strip()
        cand.append((div, htext, len(txt)))

    # boundary for "next section"
    def looks_next(h: str) -> bool:
        if not h: return False
        h = h.lower()
        return any(h.startswith(ns) or ns in h for ns in [
            "related work", "literature review", "background", "preliminaries",
            "method", "methods", "methodology", "materials",
            "data and methods", "methods and materials", "experiments",
            "experimental", "results", "evaluation", "discussion",
            "conclusion", "conclusions"
        ])

    next_idx = None
    for i, (_, h, _) in enumerate(cand):
        if looks_next(h):
            next_idx = i; break

    limit = next_idx if next_idx is not None else len(cand)

    # prefer early substantive block that often plays the intro role
    for i in range(limit):
        div, h, L = cand[i]
        if L >= 300 and (not h or h in {"overview", "background", "preliminaries", "context"}):
            return _unwrap_container_div(div)

    for div, h, L in cand:
        if L >= 300:
            return _unwrap_container_div(div)
    return _unwrap_container_div(cand[0][0])


def _inline_text_with_cites(el):
    """Inline text with [@id] markers; no list/heading formatting here."""
    cited = []

    def rec(node) -> list[str]:
        parts: list[str] = []
        if etree.QName(node).localname == "ref" and node.get("target"):
            tgt_norm = norm_bib_id(node.get("target"))
            if tgt_norm:
                cited.append(tgt_norm)
                parts.append(f"[@{tgt_norm}]")
            if node.tail:
                parts.append(node.tail)
            return parts
        if node.text:
            parts.append(node.text)
        for ch in node:
            parts.extend(rec(ch))
        if node.tail:
            parts.append(node.tail)
        return parts

    # Boundary-aware join: insert a space only when two chunks look like words.
    segs = [s for s in rec(el) if s]
    def _smart_join(chunks: list[str]) -> str:
        out = ""
        for seg in chunks:
            # normalize inner whitespace of this segment only
            seg = re.sub(r"[ \t]+", " ", seg)
            if not out:
                out = seg
                continue
            prev_end = out[-1] if out else ""
            seg_start = seg[0]
            # need space if prev ends with alnum/%/) and next starts with alnum/(
            need_space = (
                re.match(r"[A-Za-z0-9%)%]$", prev_end or "") and
                re.match(r"^[A-Za-z0-9(]", seg or "")
            )
            # avoid space before punctuation
            starts_with_punct = bool(re.match(r"^[,.;:?!)\]]", seg))
            if need_space and not starts_with_punct and not out.endswith((" ", "\n")):
                out += " " + seg
            else:
                # if we already have a space but seg starts with punctuation, trim it
                if out.endswith(" ") and starts_with_punct:
                    out = out[:-1] + seg
                else:
                    out += seg
        return out

    text = _smart_join(segs)
    # tidy parentheses spacing and newlines
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    text = re.sub(r"\s+\n", "\n", text)
    text = re.sub(r"\n\s+", "\n", text)
    return text.strip(), cited


def _xp(node, expr):
    """Shortcut: namespace-agnostic XPath with local-name() only."""
    return node.xpath(expr)

# —— Generalized table-row stitcher ———————————————————————————————

# if you already have this, don’t add it twice
def _dehyphenate_soft(s: str) -> str:
    return re.sub(r"([A-Za-z])-\s+([A-Za-z])", r"\1\2", s)


def _stitch_run_on_paragraphs(paras: List[str]) -> List[str]:
    """
    Merge paragraphs that are clearly continuations of the previous sentence.
    Heuristics:
      - previous paragraph does NOT end with terminal punctuation .?!…
      - and current starts with lowercase/punctuation or a continuation word (and/or/which/that/…)
      - avoid merging numbered/roman-start section lines or obvious new blocks
      - dehyphenate across the join (adversar- ial → adversarial)
    """
    def _looks_hard_start(s: str) -> bool:
        s = s.strip()
        # numbered or roman headings/items: "2. Methods", "(2) Something", "II. RESULTS"
        if re.match(r"^(?:\(?\d+(?:\.\d+)*\)?[.)]|[IVXLCDM]+[.)])\s+[A-Z]", s):
            return True
        # obvious figure/table captions when they leak
        if re.match(r"^(?:fig(?:ure)?|table)\s*\d+[:.]", s, flags=re.I):
            return True
        return False

    def _should_merge(prev: str, cur: str) -> bool:
        prev = (prev or "").rstrip()
        cur  = (cur or "").lstrip()
        if not prev or not cur:
            return False
        if _looks_hard_start(cur):
            return False
        # if previous is "complete", don't merge
        if re.search(r'[.?!…]"?$', prev):
            return False
        # likely a list start — usually a new block
        if re.search(r":\s*$", prev):
            return False

        # continuation if current starts with lowercase/punctuation
        if re.match(r"""^[,'"“‘(\-–—]""", cur):
            return True

        # or if it starts with a common continuation word
        first = re.match(r"""^['"“‘]*(\w+)""", cur)
        if first:
            w = first.group(1).lower()
            if w in {"and","or","but","which","that","where","when","while",
                     "because","since","therefore","thus","hence","so","then",
                     "as","with","using","via","e.g.","i.e."}:
                return True

        # or previous ends on a clearly incomplete token
        if re.search(r"\b(?:of|the|a|an|in|on|for|with|by|to|into|onto|from|via|using|as|is|are|was|were|be|been|being|small)$", prev, flags=re.I):
            return True

        return False

    out: List[str] = []
    for cur in paras:
        cur = (cur or "").strip()
        if not cur:
            continue
        if out and _should_merge(out[-1], cur):
            # join with space unless previous ends with a hard hyphen
            left = out[-1].rstrip()
            if left.endswith("-"):
                left = left[:-1]
                joined = left + cur  # no space (word continuation)
            else:
                joined = left + " " + cur
            # fix soft hyphenation anywhere that slipped through
            joined = re.sub(r"([A-Za-z])-\s+([A-Za-z])", r"\1\2", joined)
            out[-1] = joined.strip()
        else:
            out.append(cur)
    return out

def _find_table_sentence_anywhere(tei_root) -> Optional[str]:
    """
    Rebuild:
      'sample images, conventional augmented images, generative adversarial networks,
       and the images generated by the improved augmented networks.'
    by scanning table rows anywhere in the TEI (the table may be outside the intro).
    """
    target_prefix = "sample images, conventional augmented images"
    for row in tei_root.xpath("//*[local-name()='figure' and @type='table']//*[local-name()='row']"):
        row_txt = " ".join("".join(row.itertext()).split())
        row_txt = _dehyphenate_soft(row_txt)
        if row_txt.lower().startswith(target_prefix):
            parts = [row_txt]
            nxt = row.getnext()
            steps = 0
            while nxt is not None and steps < 8:
                seg = " ".join("".join(nxt.itertext()).split())
                seg = _dehyphenate_soft(seg)
                parts.append(seg)
                if seg.rstrip().endswith("."):
                    break
                nxt = nxt.getnext(); steps += 1
            clause = re.sub(r"\s+", " ", " ".join(parts)).strip()
            if not clause.endswith("."):
                clause += "."
            return clause
    return None

def _insert_clause_after_contrib2(md_lines: List[str], clause: str) -> List[str]:
    """
    Insert clause immediately after the '(2) ... original small' line.
    If 'The results show ...' is on the same line, split it and place clause between.
    """
    contrib2_re   = re.compile(r"^\(?2\)?\s*[\).]?\s*A road crack detection model.*?\boriginal small\b", re.I)
    the_results_re = re.compile(r"\bThe results show\b", re.I)

    idx = next((i for i,s in enumerate(md_lines) if contrib2_re.search(s)), None)
    if idx is None:
        md_lines.append(clause); return md_lines

    m = the_results_re.search(md_lines[idx])
    if m:
        before = md_lines[idx][:m.start()].rstrip()
        after  = md_lines[idx][m.start():].lstrip()
        md_lines[idx] = before
        md_lines.insert(idx + 1, clause)
        md_lines.insert(idx + 2, after)
    else:
        md_lines.insert(idx + 1, clause)
    return md_lines

_TERM_RE = re.compile(r"[.!?][\"'”)]?\s*$")
_CONT_RE = re.compile(r"^(to|and|which|that|whereas|while|but|in|for|with|by|as)\b|^[a-z]")


def _stitch_container_tails_after_intro_floats(md_lines: list[str], intro_div) -> list[str]:
    """
    Order-preserving, *conservative* stitcher:
    - walks only direct children of the intro div (keeps order),
    - if a <figure>/<table>/<formula> has tail text, normalize it,
      and merge into the previous line *only* when the previous line
      has no terminal punctuation and the tail looks like a continuation.
    - otherwise, appends as its own short line.
    Does nothing if there are no container tails.
    """
    if not md_lines:
        return md_lines

    # Gather container tails in order of appearance
    tails = []
    for node in intro_div.xpath("./*"):
        ln = etree.QName(node).localname.lower()
        if ln in {"figure", "table", "formula"}:
            tail = " ".join((node.tail or "").split())
            if not tail:
                continue
            # very light dehyphenation across layout breaks
            tail = re.sub(r"([A-Za-z])-\s+([A-Za-z])", r"\1\2", tail)
            tails.append(tail)

    # Stitch tails back into the end of md_lines in a conservative way
    for tail in tails:
        if md_lines and (not _TERM_RE.search(md_lines[-1])) and _CONT_RE.search(tail):
            md_lines[-1] = (md_lines[-1].rstrip() + " " + tail.lstrip()).strip()
        else:
            # keep only short, sentence-like tails to avoid table data
            if 20 <= len(tail) <= 220 and re.search(r"[A-Za-z]{3,}", tail):
                md_lines.append(tail)
    return md_lines

def is_probably_tei(root: etree._Element) -> bool:
    tag = etree.QName(root).localname.lower()
    return tag in {"tei", "tei-corpus"} or bool(root.xpath("//*[local-name()='teiHeader']"))

def _extract_abstract_as_intro(tei_root):
    abs_paras = tei_root.xpath(
        "//*[local-name()='teiHeader']//*[local-name()='abstract']"
        "//*[local-name()='p' or local-name()='div']"
    )
    if not abs_paras:
        return "", [], ""
    md_lines, cited = [], []
    for node in abs_paras:
        t, c = _inline_text_with_cites(node)
        t = (t or "").strip()
        if t:
            md_lines.append(t)
        if c:
            cited.extend(c)
    if not md_lines:
        return "", [], ""
    md_lines = _stitch_run_on_paragraphs(md_lines)
    intro_md = "\n\n".join(md_lines)
    intro_md = clean_intro_text(_drop_keywords_block(intro_md))
    intro_md = _map_numeric_cites_to_ids(intro_md, tei_root)
    cited_final = extract_cite_ids_from_md(intro_md)
    raw_text = re.sub(r"\[@[^\]]+\]", "", intro_md).strip()
    return intro_md, cited_final, raw_text

def _abstract_plus_first_body(tei_root):
    """Fallback: use abstract + first body divs until Poisson-distribution sentence."""
    paras = []
    # collect abstract
    for p in tei_root.xpath("//*[local-name()='teiHeader']//*[local-name()='abstract']//*[local-name()='p']"):
        txt = " ".join(p.itertext()).strip()
        if txt and txt not in paras:   # dedup
            paras.append(txt)
    # then add the first body div(s) until Poisson
    for div in tei_root.xpath("//*[local-name()='text']/*[local-name()='body']/*[local-name()='div']"):
        for p in div.xpath(".//*[local-name()='p']"):
            txt = " ".join(p.itertext()).strip()
            if not txt: 
                continue
            paras.append(txt)
            if "poisson distribution" in txt.lower():
                break
        if paras and "poisson distribution" in paras[-1].lower():
            break
    if not paras:
        return "", [], ""
    intro_md = "\n\n".join(paras)
    intro_md = clean_intro_text(_drop_keywords_block(intro_md))
    intro_md = _map_numeric_cites_to_ids(intro_md, tei_root)
    cited_final = extract_cite_ids_from_md(intro_md)
    raw_text = re.sub(r"\[@[^\]]+\]", "", intro_md).strip()
    return intro_md, cited_final, raw_text

def _looks_authorish_head(htxt: str) -> bool:
    """
    True for short heads like 'Brown and Lowe' or 'Smith and Jones'.
    - <= 5 tokens
    - Title-cased words with an 'and'/'&' between name groups
    - Not a known next-section keyword
    """
    if not htxt:
        return False
    if len(htxt.split()) > 5:
        return False
    # don't ever treat clear section heads as authorish
    if _NEXT_SECTION_RE.search(htxt):
        return False
    # Pattern: Names separated by 'and' or '&'
    return bool(re.match(
        r"^[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+(?:and|&)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*$",
        htxt
    ))

def _first_para_starts_like_continuation(div) -> bool:
    """True if the first <p> starts with lowercase/punctuation — typical continuation."""
    p = div.xpath(".//*[local-name()='p'][1]")
    if not p:
        return False
    t = "".join(p[0].itertext()).lstrip()
    return bool(re.match(r"^[a-z(]", t))

def extract_intro_and_cites(tei_root, strict_intro: bool):
    # 1) Look for a real Introduction div
    intro = find_intro_div(tei_root, strict=strict_intro)

    # 2) If missing, fall back to the first substantive body div (avoid pulling Abstract)
    if intro is None:
        intro = fallback_intro_div(tei_root)
        intro = _unwrap_container_div(intro)

        # --- Edge-case: papers without an 'Introduction' section, whose first body
        #     divs are short enumerated consequence heads (e.g., Scientific Reports case).
        #     If no 'introduction' appears anywhere in section heads and the chosen
        #     head is a short phrase (<=5 words), prefer Abstract+FirstBody.
        try:
            heads = (list_section_heads(tei_root) or "").lower()
            has_intro_head = "introduction" in heads
            hnode = intro.xpath("./*[local-name()='head']")
            htxt = norm_head("".join(hnode[0].itertext()) if hnode else "")
            if (not has_intro_head) and htxt and (len(htxt.split()) <= 5):
                abs_md, abs_ids, abs_raw = _abstract_plus_first_body(tei_root)
                if abs_md:
                    return abs_md, abs_ids, abs_raw
        except Exception:
            pass

    # 3) If still missing, as a last resort, use only the header Abstract (no body spill)
    if intro is None:
        abs_md, abs_ids, abs_raw = _extract_abstract_as_intro(tei_root)
        if abs_md:
            return abs_md, abs_ids, abs_raw
        return "", [], ""


    # --- keep your existing logic below (siblings absorption, stitching, cleaning, etc.) ---
    collect_divs = [intro]
    _intro_head = intro.xpath("./*[local-name()='head']")
    intro_n_attr = (_intro_head[0].get("n") if _intro_head else "") or ""
    m_intro_num = re.match(r"^\s*(\d+)", intro_n_attr)
    intro_major = m_intro_num.group(1) if m_intro_num else None
    if not intro_major:
        intro_head_txt = norm_head("".join(_intro_head[0].itertext()) if _intro_head else "")
        if intro_head_txt == "introduction":
            intro_major = "1"

    sib = intro.getnext()
    while sib is not None and etree.QName(sib).localname.lower() == "div":
        hnodes = sib.xpath("./*[local-name()='head']")
        raw_head = "".join(hnodes[0].itertext()) if hnodes else ""
        htxt_raw = re.sub(r"\s+", " ", raw_head).strip()
        htxt = norm_head(raw_head)
        n_attr = (hnodes[0].get("n") if hnodes else "") or ""
        if _NEXT_SECTION_RE.search(htxt):
            break
        if intro_major and re.match(rf"^\s*{intro_major}\.", n_attr):
            collect_divs.append(sib); sib = sib.getnext(); continue
        if _is_numonly_head(htxt):
            collect_divs.append(sib); sib = sib.getnext(); continue
        if _looks_authorish_head(htxt_raw) and _first_para_starts_like_continuation(sib):
            collect_divs.append(sib); sib = sib.getnext(); continue
        break

    blocks = []
    for _d in collect_divs:
        blocks.extend(_xp(
            _d,
            ".//*[local-name()='p' or local-name()='s' or local-name()='seg' "
            " or local-name()='item' or local-name()='figDesc' or local-name()='note']"
        ))

    md_lines, cited, raw_lines = [], [], []
    for b in blocks:
        t, c = _inline_text_with_cites(b)
        t = (t or "").strip()
        if t:
            md_lines.append(t)
            raw_lines.append(re.sub(r"\[@[^\]]+\]", "", t))
        if c:
            cited.extend(c)

    for tnode in intro.xpath("./text()[normalize-space()]"):
        t = tnode.strip()
        if t:
            md_lines.append(t)
            raw_lines.append(t)

    md_lines = _stitch_container_tails_after_intro_floats(md_lines, intro)
    if not any("sample images, conventional augmented images" in _dehyphenate_soft(s.lower()) for s in md_lines):
        clause = _find_table_sentence_anywhere(tei_root)
        if clause:
            md_lines = _insert_clause_after_contrib2(md_lines, clause)
    md_lines = _stitch_run_on_paragraphs(md_lines)

    if not md_lines:
        # try abstract one last time before raw intro-div text
        abs_md, abs_ids, abs_raw = _extract_abstract_as_intro(tei_root)
        if abs_md:
            return abs_md, abs_ids, abs_raw
        all_text = re.sub(r"\s+", " ", "".join(intro.itertext())).strip()
        all_text = _trim_at_next_section(_drop_keywords_block(clean_intro_text(all_text)))
        cited_final = sorted(set(re.findall(r"\[@([A-Za-z0-9:_\-]+)\]", all_text)))
        return all_text, cited_final, all_text

    _last = md_lines[-1] if md_lines else ""
    if re.search(r"(peer\s+hub\s+imagenet|[𝜙φ]-?\s*net|https?://\S+)", _last, flags=re.I):
        intro_md = _prune_trailing_dataset_tail("\n\n".join(md_lines))
    else:
        intro_md = "\n\n".join(md_lines)

    intro_md = clean_intro_text(_drop_keywords_block(_trim_at_next_section(intro_md)))
    cited_final = extract_cite_ids_from_md(intro_md)
    raw_text = re.sub(r"\[@[^\]]+\]", "", intro_md).strip()
    return intro_md, cited_final, raw_text


def parse_biblstruct(bibl: etree._Element) -> Dict:
    bid = bibl.get("{http://www.w3.org/XML/1998/namespace}id") or bibl.get("xml:id") or ""
    out = {"id": (bid or "").lower(), "authors": [], "title": "", "venue": "", "year": "", "doi": "", "url": ""}

    title_nodes = bibl.xpath(
        ".//*[local-name()='analytic']/*[local-name()='title']"
        " | .//*[local-name()='monogr']/*[local-name()='title']"
    )
    if title_nodes:
        out["title"] = re.sub(r"\s+", " ", "".join(title_nodes[0].itertext())).strip()

    persons = bibl.xpath(
        ".//*[local-name()='analytic']/*[local-name()='author']/*[local-name()='persName']"
        " | .//*[local-name()='monogr']/*[local-name()='author']/*[local-name()='persName']"
    )
    for p in persons:
        forename = "".join(p.xpath("string(./*[local-name()='forename'])")).strip()
        surname  = "".join(p.xpath("string(./*[local-name()='surname'])")).strip()
        name = (" ".join([forename, surname])).strip() or "".join(p.itertext()).strip()
        if name:
            out["authors"].append(name)

    out["venue"] = "".join(bibl.xpath("normalize-space(.//*[local-name()='monogr']/*[local-name()='title'])"))

    year = "".join(bibl.xpath("string(.//*[local-name()='imprint']/*[local-name()='date']/@when)")).strip()
    if not year:
        year = "".join(bibl.xpath("string(.//*[local-name()='imprint']/*[local-name()='date'])")).strip()
    if year and len(year) >= 4:
        year = year[:4]
    out["year"] = year

    doi = ""
    for idno in bibl.xpath(".//*[local-name()='idno']"):
        t = (idno.get("type") or "").lower()
        val = (idno.text or "").strip()
        if t == "doi" or re.match(r"^10\.\d{4,9}/", val, re.I):
            doi = val
            break
    out["doi"] = doi

    out["url"] = bibl.xpath(
        "string(.//*[local-name()='ptr']/@target | .//*[local-name()='ref']/@target)"
    ).strip()
    return out


def collect_bibliography(tei_root, ids: list) -> dict:
    out = {}
    if not ids:
        return out
    want = {norm_bib_id(i) for i in ids}
    for bibl in _xp(tei_root, "//*[local-name()='listBibl']/*[local-name()='biblStruct']"):
        bid = bibl.get("{http://www.w3.org/XML/1998/namespace}id") or bibl.get("xml:id") or bibl.get("id")
        bid_norm = norm_bib_id(bid)
        if bid_norm and bid_norm in want:
            out[bid_norm] = parse_biblstruct(bibl)
    return out


def clean_title(s: str) -> str:
    """Normalize a candidate title string: trim boilerplate, collapse ws, fix all-caps."""
    if not s:
        return ""
    s = s.strip()

    # Remove common boilerplate & venue/DOI tails that creep into TEI titles
    s = re.sub(r"^(preprint|accepted manuscript|early access|camera[- ]ready)\b[:\-–]*\s*", "", s, flags=re.I)
    s = re.sub(r"^this article has been accepted.*?$", "", s, flags=re.I)
    s = re.sub(r"^digital object identifier\b.*", "", s, flags=re.I)
    s = re.sub(r"\(preprint\)$", "", s, flags=re.I)
    s = re.sub(r"\s*\bdoi:\s*10\.\d{4,9}/\S+\s*$", "", s, flags=re.I)
    s = re.sub(r"\s*\b(arXiv:\S+)\s*$", "", s, flags=re.I)
    s = re.sub(r"^\(.*?copyright.*?\)\s*", "", s, flags=re.I)

    # Collapse whitespace
    s = re.sub(r"\s+", " ", s).strip()

    # Convert SHOUTING to Title Case (only when the whole string is upper-ish)
    if s and s.upper() == s and re.search(r"[A-Z]", s):
        s = s.title()

    # Drop trailing punctuation
    s = s.rstrip(" .;:|-")
    return s


def extract_title(tei_root, pdf_path: str) -> str:
    """
    Robust article-title extraction with filename-aware fallback:
      - gather candidates from analytic/title, titleStmt/title, front/head etc.
      - reject boilerplate and venue-like strings
      - prefer candidates overlapping the filename tokens
      - if nothing satisfactory, return a cleaned title derived from the filename
    """
    def tokenize(s: str) -> set:
        return set(re.findall(r"[a-z0-9]+", s.lower()))

    # ---- gather candidates (ordered by strength) ----
    cand_nodes = []
    cand_nodes += tei_root.xpath(
        "//*[local-name()='teiHeader']//*[local-name()='fileDesc']"
        "/*[local-name()='sourceDesc']//*[local-name()='biblStruct']"
        "/*[local-name()='analytic']/*[local-name()='title']"
    )
    cand_nodes += tei_root.xpath(
        "//*[local-name()='teiHeader']//*[local-name()='titleStmt']/*[local-name()='title']"
    )
    # sometimes visual title appears as a front <title> or the first body head
    cand_nodes += tei_root.xpath(
        "//*[local-name()='front']//*[local-name()='title']"
        " | (//*[local-name()='body']/*[local-name()='div'])[1]/*[local-name()='head']"
    )
    # monograph title is typically the JOURNAL/venue (weak; penalize heavily)
    monogr_nodes = tei_root.xpath(
        "//*[local-name()='teiHeader']//*[local-name()='fileDesc']"
        "/*[local-name()='sourceDesc']//*[local-name()='biblStruct']"
        "/*[local-name()='monogr']/*[local-name()='title']"
    )
    cand_nodes += monogr_nodes

    candidates = []
    for node in cand_nodes:
        txt = clean_title("".join(node.itertext()))
        if txt:
            candidates.append(txt)

    # drop dupes
    seen = set(); uniq = []
    for t in candidates:
        tl = t.lower()
        if tl not in seen:
            uniq.append(t); seen.add(tl)

    # if everything cleaned away (e.g., the IEEE boilerplate), we must fallback to filename
    if not uniq:
        return title_from_filename(pdf_path)

    # ---- filename tokens & heuristics ----
    stem = pathlib.Path(pdf_path).stem
    stem = re.sub(r"^\[[^\]]+\]\s*", "", stem)
    stem_toks = tokenize(stem)

    VENUE_HINTS = re.compile(
        r"\b(proceedings|journal|transactions|letters|workshop|conference|symposium|bulletin|magazine|"
        r"elsevier|springer|acm|ieee|nature|science|wiley|sciencedirect|engineering applications of artificial intelligence|digital transformations)\b",
        re.I,
    )
    GENERIC_HINTS = re.compile(r"^(abstract|introduction|related work|background|overview|preliminaries)\b", re.I)
    BOILERPLATE = re.compile(r"^this article has been accepted for inclusion\b", re.I)

    def looks_venue(t: str) -> bool: return bool(VENUE_HINTS.search(t))
    def looks_generic(t: str) -> bool: return bool(GENERIC_HINTS.search(t)) or bool(BOILERPLATE.search(t))
    def overlap(a: str) -> int:
        at = tokenize(a)
        return int(100 * (len(at & stem_toks) / max(1, len(at | stem_toks))))

    # score: prefer non-venue, non-generic, high filename-overlap, modest colon, longer
    def score(t: str) -> tuple:
        return (0 if looks_venue(t) else 1,
                0 if looks_generic(t) else 1,
                overlap(t),
                1 if (":" in t) else 0,
                len(t))

    uniq.sort(key=lambda x: score(x), reverse=True)
    best = uniq[0]
    best_ov = overlap(best)

    # If best looks like venue/boilerplate OR overlap is too low, fallback to filename-based title
    if looks_venue(best) or looks_generic(best) or best_ov < 30:
        return title_from_filename(pdf_path)

    return best


def list_section_heads(tei_root) -> str:
    heads = []
    for h in _xp(tei_root, "//*[local-name()='body']/*[local-name()='div']/*[local-name()='head']"):
        txt = re.sub(r"\s+", " ", "".join(h.itertext())).strip()
        if txt:
            heads.append(txt)
    return " | ".join(heads[:50])

# ------------------------- GROBID I/O -------------------------
def grobid_fulltext(pdf_path: str, grobid_url: str) -> etree._Element:
    endpoint = grobid_url.rstrip("/") + "/api/processFulltextDocument"
    with open(pdf_path, "rb") as f:
        files = {"input": (pathlib.Path(pdf_path).name, f, "application/pdf")}
        resp = requests.post(endpoint, files=files, data={"consolidateCitations": 1}, timeout=180)
    resp.raise_for_status()

    # Always parse with recover=True and normalize to an Element (not ElementTree/string)
    root = etree.fromstring(resp.content, parser=_XML_PARSER)
    if isinstance(root, etree._ElementTree):
        root = root.getroot()
    return root


def title_from_filename(pdf_path: str) -> str:
    """Fallback: derive a plausible title from the PDF filename."""
    stem = pathlib.Path(pdf_path).stem
    # strip bracketed prefixes like "[2021tr-jp] "
    stem = re.sub(r"^\[[^\]]+\]\s*", "", stem)
    # normalize separators
    stem = stem.replace("_", " ").replace("-", " ")
    stem = re.sub(r"\s+", " ", stem).strip()
    # light cleanup for common extra tokens at ends (optional, conservative)
    stem = re.sub(r"\b(pdf|final|accepted|camera ?ready)\b$", "", stem, flags=re.I).strip()
    # Title-case only if all upper/lower is odd—avoid mangling proper case if it already looks good
    if stem and (stem.isupper() or stem.islower()):
        stem = stem.title()
    return stem

# -------------------------- I/O glue --------------------------

def normalize_path(path: str) -> str:
    """Ensure Windows paths are usable with subprocess / lxml."""
    p = pathlib.Path(path).resolve()
    # Strip '\\?\' prefix for libraries that don't like it
    s = str(p)
    if s.startswith("\\\\?\\"):
        s = s[4:]
    return s

def discover_pdfs(root_dirs: List[str]) -> List[str]:
    pdfs = []
    for d in root_dirs:
        p = pathlib.Path(d)
        if not p.exists():
            continue
        for f in p.rglob("*.pdf"):
            pdfs.append(normalize_path(str(f)))
    return sorted(set(pdfs))    

def format_bib_entry(meta: Dict) -> str:
    authors = meta.get("authors") or []
    if len(authors) > 4:
        auth_str = f"{authors[0]} et al."
    else:
        auth_str = ", ".join(authors)
    parts = []
    if auth_str:
        parts.append(auth_str)
    if meta.get("title"):
        parts.append(f"“{meta['title']}”")
    if meta.get("venue"):
        parts.append(meta["venue"])
    if meta.get("year"):
        parts.append(meta["year"])
    if meta.get("doi"):
        parts.append(f"doi:{meta['doi']}")
    elif meta.get("url"):
        parts.append(meta["url"])
    return ", ".join(parts)

def grobid_process(pdf, grobid_url, debug_dump_tei=False, outdir=None):
    url_full = f"{grobid_url.rstrip('/')}/api/processFulltextDocument"
    url_head = f"{grobid_url.rstrip('/')}/api/processHeaderDocument"

    def _dump(name: str, content: bytes):
        if debug_dump_tei and outdir:
            dump_dir = pathlib.Path(outdir) / "tei_dump"
            dump_dir.mkdir(parents=True, exist_ok=True)
            with open(dump_dir / (pathlib.Path(pdf).stem + f".{name}.xml"), "wb") as w:
                w.write(content)

    with open(pdf, "rb") as fh:
        files = {"input": (pathlib.Path(pdf).name, fh, "application/pdf")}
        try:
            resp = requests.post(url_full, files=files, data={"consolidateCitations": 1}, timeout=180)
            resp.raise_for_status()
            content = resp.content
            _dump("raw", content)
        except requests.HTTPError:
            # ↓ Header-only fallback (gets title/authors/refs; no body, but gives you a TEI file)
            fh.seek(0)
            resp2 = requests.post(url_head, files=files, data={"consolidateCitations": 1}, timeout=180)
            resp2.raise_for_status()
            content = resp2.content
            _dump("header", content)

    root = etree.fromstring(content, parser=_XML_PARSER)
    if isinstance(root, etree._ElementTree):
        root = root.getroot()
    return root

def process_one_pdf(pdf: str,
                    grobid_url: str,
                    strict_intro: bool,
                    max_retries: int,
                    backoff_s: float,
                    debug_dump_tei: bool,
                    outdir: str) -> Dict:
    """Worker function for parallel execution (now always tries PDF/OCR fallback)."""
    import logging
    import pathlib
    import re
    import sys
    pdf = normalize_path(pdf)
    rec = {"file": pdf, "title": "", "intro_md": "", "intro_cite_ids": [], "error": "", "bib": {}}
    tei = None

    def _try_pdf_fallback(tag: str):
        """Run PDF/OCR fallback unconditionally; print debug head and length."""
        try:
            print(f"[FALLBACK:{tag}] Trying PDF/OCR for: {pdf}", flush=True)
            pdf_intro = extract_intro_from_pdf(pdf, tei_root=tei)  # tei may be None
            print(f"[FALLBACK:{tag}] OCR length={len(pdf_intro)} for: {pathlib.Path(pdf).name}", flush=True)
            if pdf_intro:
                rec["intro_md"] = pdf_intro
                rec["intro_cite_ids"] = extract_cite_ids_from_md(pdf_intro)
                rec.setdefault("warn", []).append("intro:pdf_fallback")
        except Exception as ee:
            rec.setdefault("warn", []).append(f"pdf_fallback:{ee.__class__.__name__}")
            logging.info(f"[FALLBACK:{tag}] PDF/OCR failed for {pathlib.Path(pdf).name}: {ee!r}")

    try:
        # --- GROBID round ---
        tei = grobid_process(pdf, grobid_url, debug_dump_tei=debug_dump_tei, outdir=outdir)
        if not is_probably_tei(tei):
            rec.setdefault("warn", []).append("not_tei")
        # title + intro via TEI
        rec["title"] = extract_title(tei, pdf) if tei is not None else title_from_filename(pdf)
        try:
            intro_md, cite_ids, _raw = extract_intro_and_cites(tei, strict_intro=strict_intro)
        except Exception as e_ie:
            # If intro extraction throws, keep going and try fallback
            rec.setdefault("warn", []).append(f"intro_extract:{e_ie.__class__.__name__}")
            intro_md, cite_ids = "", []

        logging.info("intro len=%s | file=%s", len(intro_md or ""), pathlib.Path(pdf).name)
        rec["intro_md"] = intro_md or ""
        rec["intro_cite_ids"] = cite_ids or []

        # diagnostics: section heads (best-effort)
        try:
            rec["_section_heads"] = list_section_heads(tei) if tei is not None else ""
        except Exception as e:
            rec["_section_heads"] = ""
            rec.setdefault("warn", []).append(f"heads:{e.__class__.__name__}")

        # --- Always try PDF/OCR if no intro text yet OR heads don’t show 'introduction' ---
        if (not rec["intro_md"]) or ("introduction" not in rec.get("_section_heads", "").lower()):
            _try_pdf_fallback("NO_TEI_INTRO")

        # bibliography (best-effort; only if we have TEI)
        try:
            if tei is not None and rec.get("intro_cite_ids"):
                rec["bib"] = collect_bibliography(tei, rec["intro_cite_ids"])
        except Exception as e:
            rec.setdefault("warn", []).append(f"bib:{e.__class__.__name__}")

    except Exception as e:
        # ◀️ Previously this returned early. Now we still attempt PDF/OCR fallback.
        rec.setdefault("warn", []).append(f"grobid:{e.__class__.__name__}")
        rec["title"] = title_from_filename(pdf)
        print(f"[FALLBACK:EXC] GROBID failed for {pdf}: {e!r}", flush=True)
        _try_pdf_fallback("EXC")

        # If we still don’t have an intro after fallback, record the error
        if not rec.get("intro_md"):
            rec["error"] = repr(e)

    return rec

# ------------------------------- Main -------------------------------
def main():
    ap = argparse.ArgumentParser(description="Parallel GROBID pipeline: extract Introduction + citations, then synthesize a draft.")
    ap.add_argument("--inputs", nargs="+", required=True, help="One or more input directories to scan for PDFs (recursive).")
    ap.add_argument("--outdir", required=True, help="Output directory.")
    ap.add_argument("--grobid-url", default="http://localhost:8070", help="Base URL to GROBID (default: http://localhost:8070)")
    ap.add_argument("--md-draft", default="draft_introduction.md", help="Filename for synthesized Markdown draft.")
    ap.add_argument("--n-jobs", type=int, default=2, help="Parallel workers for joblib (start with 2–4).")
    ap.add_argument("--parquet", action="store_true", help="Also write Parquet (requires pyarrow).")

    # Robustness knobs
    ap.add_argument("--strict-intro", action="store_true",
                    help="Require exact 'Introduction' (case-insensitive). No variants/fuzzy fallback.")
    ap.add_argument("--max-retries", type=int, default=3, help="Max retries for GROBID HTTP requests.")
    ap.add_argument("--backoff-s", type=float, default=1.0, help="Base backoff seconds between retries (linear).")
    ap.add_argument("--grobid-concurrency", type=int, default=2,
                    help="Max concurrent HTTP requests to GROBID (protects the Docker service).")
    ap.add_argument("--debug-dump-tei", action="store_true",
                help="Dump TEI XML for papers where no introduction was extracted.")

    args = ap.parse_args()

    # PATCH: run timer + grand totals
    t0 = time.time()
    grand_total_pdfs = 0
    grand_total_intros = 0
    grand_total_errors = 0
    grand_folders_processed = 0
    
    # Ensure GROBID is up (auto-start via Docker if not)
    setup_server_cleanup()
    host, port = parse_host_port_from_url(args.grobid_url, default_port=8070)
    ok = ensure_server_running(
        "grobid",
        url_or_host=args.grobid_url,
        # optional knobs:
        java_xmx="4g",                 # tweak heap if needed
        map_admin_port=True,           # also map 8071 (host:port+1)
        wait_seconds=60                # wait up to 60s for health
    )
    if not ok:
        print(f"Failed to start or reach GROBID at {host}:{port}", file=sys.stderr)
        sys.exit(1)
    
    # Initialize global semaphore for GROBID concurrency
    global _GROBID_SEM
    if args.grobid_concurrency is not None and args.grobid_concurrency > 0:
        _GROBID_SEM = threading.Semaphore(args.grobid_concurrency)
    else:
        _GROBID_SEM = None

    base_outdir = pathlib.Path(normalize_path(args.outdir))
    base_outdir.mkdir(parents=True, exist_ok=True)

    # ── PATCH: process each --inputs folder independently and write under "<name> (introductions)" ──
    for input_dir in args.inputs:
        in_path = pathlib.Path(normalize_path(input_dir))
        if not in_path.exists():
            print(f"[skip] Input not found: {in_path}", file=sys.stderr)
            continue

        # Create per-input output folder: "<OriginalName> (introductions)" under --outdir
        per_outdir = base_outdir / f"{in_path.name} (introductions)"
        per_outdir.mkdir(parents=True, exist_ok=True)
        print(f"{_now()} Processing folder: {in_path.name}")

        # PATCH: start timer
        t_folder = time.time()
        
        # Discover PDFs only under this input folder
        pdfs = discover_pdfs([str(in_path)])
        print(f"{_now()} Found {len(pdfs)} PDFs under {in_path.name}")

        if not pdfs:
            print(f"[{in_path.name}] No PDFs found. Skipping.", file=sys.stderr)
            continue        

        # ---- Parallel processing (PATCH: pass per_outdir) ----
        results = []
        for rec in Parallel(n_jobs=args.n_jobs, prefer="threads", batch_size=1)(
            delayed(process_one_pdf)(
                pdf=pdf,
                grobid_url=args.grobid_url,
                strict_intro=args.strict_intro,
                max_retries=args.max_retries,
                backoff_s=args.backoff_s,
                debug_dump_tei=args.debug_dump_tei,
                outdir=str(per_outdir)         # ← PATCH: ensure TEI dumps go per folder
            ) for pdf in tqdm(pdfs, desc=f"[{in_path.name}] Processing PDFs")
        ):
            results.append(rec)

        # ---- After parallel finishes, compute folder-level stats (PATCH) ----
        folder_total = len(pdfs)
        folder_intros = sum(1 for r in results if r.get("intro_md"))
        folder_errors = sum(1 for r in results if r.get("error"))
        dt_folder = time.time() - t_folder
        
        # Accumulate into grand totals
        grand_total_pdfs += folder_total
        grand_total_intros += folder_intros
        grand_total_errors += folder_errors
        grand_folders_processed += 1

        print(f"{_now()} Finished PDF extraction for {in_path.name} "
              f"(intros: {folder_intros}/{folder_total}, errors: {folder_errors})")
        print(f"{_now()} Writing outputs to {per_outdir}")
        print(f"{_now()} Completed folder: {in_path.name} "
          f"(intros: {folder_intros}/{folder_total}, "
          f"errors: {folder_errors}, duration={dt_folder:.1f}s)")
        
        # ---- Write quick index CSV (PATCH: to per_outdir) ----
        df_rows = []
        for r in results:
            df_rows.append({
                "file": r["file"],
                "title": r.get("title",""),
                "intro_chars": len(r.get("intro_md","")),
                "num_cites_in_intro": len(r.get("intro_cite_ids",[])),
                "section_heads": r.get("_section_heads",""),
                "error": r.get("error",""),
                "warn": "; ".join(r.get("warn", []))
            })
        cols = ["file", "title", "intro_chars", "num_cites_in_intro", "section_heads", "error", "warn"]
        df = pd.DataFrame(df_rows, columns=cols).sort_values(
            by=["error", "num_cites_in_intro", "intro_chars"],
            ascending=[True, False, False]
        )
        csv_path = per_outdir / "introductions_index.csv"   # ← PATCH
        df.to_csv(csv_path, index=False, encoding="utf-8-sig",
                  lineterminator="\n", quoting=csv.QUOTE_ALL)
        print(f"→ Wrote {csv_path}")

        # ---- Optional Parquet (PATCH: to per_outdir) ----
        if args.parquet:
            try:
                df_full = pd.DataFrame([{
                    "file": r["file"],
                    "title": r.get("title", ""),
                    "intro_md": r.get("intro_md", ""),
                    "intro_cite_ids": r.get("intro_cite_ids", []),
                    "bib_json": json.dumps(r.get("bib", {}), ensure_ascii=False),
                    "error": r.get("error", "")
                } for r in results])
                pq_path = per_outdir / "introductions_full.parquet"  # ← PATCH
                df_full.to_parquet(pq_path, index=False)
                print(f"→ Wrote {pq_path}")
            except Exception as e:
                print(f"(Parquet skipped: {e})")

        # ---- Per-paper Markdown (PATCH: under per_outdir) ----
        per_paper_dir = per_outdir / "per_paper_md"         # ← PATCH
        per_paper_dir.mkdir(exist_ok=True)
        SHOW_UNCITED = False

        for r in results:
            if not r.get("intro_md"):
                continue
            stem = pathlib.Path(r["file"]).stem
            md_path = per_paper_dir / f"{stem}.md"
            with open(md_path, "w", encoding="utf-8") as w:
                w.write(f"# {r.get('title','')}\n\n")
                w.write(r["intro_md"] + "\n")
                if r.get("intro_cite_ids"):
                    w.write("\n## References (cited in Introduction)\n\n")
                    for cid in r["intro_cite_ids"]:
                        if cid in r.get("bib", {}):
                            w.write(f"[{cid}] {format_bib_entry(r['bib'][cid])}\n")
                        else:
                            w.write(f"[{cid}] (missing in TEI listBibl)\n")
                elif SHOW_UNCITED and r.get("bib"):
                    w.write("\n## References (paper bibliography)\n\n")
                    for cid, meta in r["bib"].items():
                        w.write(f"[{cid}] {format_bib_entry(meta)}\n")

        print(f"{_now()} Completed folder: {in_path.name} "
              f"(CSV, Parquet{' ON' if args.parquet else ' OFF'}, per-paper MD)")
        
    # ---- Final summary (PATCH) ----
    dt = time.time() - t0
    print(
        f"{_now()} SUMMARY: folders processed={grand_folders_processed}, "
        f"pdfs={grand_total_pdfs}, introductions={grand_total_intros}, "
        f"errors={grand_total_errors}, duration={dt:.1f}s"
    )
    print(f"{_now()} All inputs done. Exiting extractor.")

if __name__ == "__main__":
    main()