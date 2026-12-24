# Papers or Articles Introduction Assimilator and Synthesizer

> **Citation-grounded introduction synthesis using SBERT and OpenAI/Anthropic API**

Writing the introduction section of a research paper is one of the most demanding intellectual tasks in academic work. A well-crafted introduction must simultaneously establish the broader scientific context, survey and synthesise the state of the art across dozens of prior publications, identify the precise gap or unresolved problem that motivates the new study, and do all of this while correctly attributing every factual claim to the exact paper that supports it. For researchers working in rapidly evolving fields — computer vision, structural health monitoring, civil engineering inspection, generative AI, and similar domains — this means reading, digesting, and cross-referencing anywhere from 30 to 200 prior papers before writing a single sentence of their own. The cognitive load of this process is enormous: claims must be remembered, sources must be tracked, and the synthesised narrative must flow coherently without misattributing ideas or inventing connections that the literature does not support. The problem is compounded by citation discipline — every sentence that presents a fact about prior work must be backed by the correct reference key, and hallucinating or misplacing a citation is a serious academic error that peer reviewers will catch and penalise.

This project addresses that challenge directly with a two-stage, fully automated pipeline that treats the introduction-writing problem as a structured information extraction and grounded text synthesis task. In the first stage, the pipeline ingests any number of PDF files — spanning entire topic folders of research papers — and submits each one to GROBID, a state-of-the-art academic document parser running locally in Docker. GROBID returns a richly structured TEI XML document from which the pipeline extracts only the Introduction section of each paper, along with every inline citation it contains, mapped to the full bibliography entry (author, title, venue, year, DOI). This extraction is robust by design: a multi-level detection cascade handles numbered headings, variant section names, letter-spaced OCR artefacts, and papers that lack an explicit "Introduction" label entirely. For scanned or image-only PDFs, the pipeline automatically triggers OCR using Tesseract, with a two-column layout splitter to handle journal double-column formats. Extensive noise-cleaning rules strip running headers, page numbers, affiliation blocks, copyright lines, figure captions, and keyword blocks that PDF layout engines commonly insert into the body text. The result for each paper is a clean Markdown introduction with Pandoc-style citation markers (`[@b5]`) that reference a harvested bibliography dictionary. All results are saved to a Parquet file — an efficient binary table format — that feeds directly into Stage 2.

In the second stage, the pipeline reads the harvested introductions and synthesises a single, coherent, citation-grounded draft introduction from the collective knowledge of all the papers. Two synthesis paths are available. The local extractive path — which requires no API key and runs entirely offline — classifies every paragraph from every introduction into one of seven thematic buckets (background, problem statement, data challenges, methodology, results, research gap, contributions), then uses Maximal Marginal Relevance with Sentence-BERT or TF-IDF embeddings to select the most representative and diverse paragraphs from each bucket, allocating a configurable word budget across them. The LLM synthesis path — which supports OpenAI GPT-4.1 and Anthropic Claude — implements a hierarchical Map-Reduce-Synthesize pipeline: evidence snippets are packed into token-budgeted shards using tiktoken and summarised in parallel (Map), the shard summaries are merged into a single synopsis (Reduce), and finally a brand-new introduction is written grounded solely in the verified evidence (Synthesize). Critically, the recommended script (`build_folders_drafts_tight_cite.py`) enforces citation correctness after LLM generation through a deterministic re-attribution step: every citation marker in the output is checked against the top-K most semantically similar evidence sentences, and any citation ID not supported by retrieved evidence is removed, preventing the model from hallucinating references. BibTeX entries for all surviving citations are automatically fetched via DOI content negotiation or the Crossref API and appended to the output file, making the draft immediately usable in LaTeX or Overleaf.

---

## Table of Contents

1. [What Does This Tool Do? (Plain-English Overview)](#1-what-does-this-tool-do)
2. [How It Works — The Full Methodology](#2-how-it-works--the-full-methodology)
   - [Stage 1 — PDF Extraction](#stage-1--pdf-extraction)
   - [Stage 2 — Draft Synthesis](#stage-2--draft-synthesis)
3. [Files in This Repository](#3-files-in-this-repository)
4. [Prerequisites — What You Need to Install](#4-prerequisites--what-you-need-to-install)
5. [Quick-Start Guide (Step-by-Step)](#5-quick-start-guide-step-by-step)
6. [Detailed Script Reference](#6-detailed-script-reference)
   - [extract\_intros\_grobid\_parallel.py](#extract_intros_grobid_parallelpy)
   - [build\_folders\_drafts\_tight\_cite.py](#build_folders_drafts_tight_citepy)
   - [build\_folder\_drafts\_flex\_cite.py](#build_folder_drafts_flex_citepy)
   - [server\_manager.py](#server_managerpy)
   - [inspect\_tei.py](#inspect_teipy)
7. [PowerShell Scripts Reference](#7-powershell-scripts-reference)
   - [run\_intros.ps1](#run_introsps1)
   - [build\_folder\_drafts.ps1](#build_folder_draftsps1)
8. [Output Files Explained](#8-output-files-explained)
9. [Configuration Knobs and Tuning Tips](#9-configuration-knobs-and-tuning-tips)
10. [Troubleshooting](#10-troubleshooting)
11. [Glossary](#11-glossary)

---

## 1. What Does This Tool Do?

Imagine you are writing a research paper and you have collected 50 to 200 PDF papers on the same topic. You want to quickly understand:

- What approaches have been tried before?
- What challenges does the field face?
- What datasets and methods are commonly used?
- What gaps or open questions remain?

Normally you would have to read all 50+ papers manually and take notes. **This tool does that automatically.**

It:

1. Reads every PDF in your folder(s).
2. Finds and extracts only the **Introduction section** from each paper — the section where authors explain the background, problem, their method, and what makes their work novel.
3. Keeps track of every **citation** (reference to another paper) mentioned in each introduction.
4. **Synthesises a single, coherent draft introduction** that summarises the collective knowledge of all the papers, with proper inline citations preserved.
5. Outputs a **BibTeX bibliography** for every reference cited in the draft, fetched automatically from the internet when possible.

The output is a Markdown file you can open in any text editor, paste into Overleaf/LaTeX, or use as a starting point for your own writing.

---

## 2. How It Works — The Full Methodology

### Stage 1 — PDF Extraction

**Script:** `extract_intros_grobid_parallel.py`

#### 2.1 GROBID Parsing

Every PDF is sent to **GROBID** (a free, open-source tool that runs in Docker). GROBID reads the PDF and returns a structured XML document called a **TEI file** (Text Encoding Initiative — a standard academic XML format). This XML contains:

- The paper title
- All section headings
- The full text of each section (with paragraph boundaries)
- A list of all bibliography entries (references at the end of the paper)
- Inline citation markers linked to those bibliography entries

#### 2.2 Introduction Section Detection

The pipeline searches the TEI XML for the Introduction section through a cascade of strategies, from most reliable to least reliable:

1. **Exact match** — looks for a `<div>` whose heading is exactly "introduction" or starts with "introduction" (e.g. "Introduction and Motivation").
2. **Curated variant match** — allows headings like "Overview", "Background and Introduction", "Introductory Remarks", etc.
3. **Fallback div** — if no explicit Introduction heading is found, picks the first substantial body section (at least 300 characters) that comes before well-known section names like "Related Work" or "Methods".
4. **Abstract fallback** — if no body section qualifies, uses the paper's Abstract instead.

The heading normalizer handles common OCR and formatting problems:

- Letter-spaced text: "I N T R O D U C T I O N" → "INTRODUCTION"
- Soft hyphens in headings: "Intro-duction" → "Introduction"
- Numbered headings: "1. Introduction", "I. Introduction", "(1) Introduction"
- Mixed-case variants: "INTRODUCTION", "introduction", "Introduction"

#### 2.3 Sibling Section Absorption

Some papers split the introduction content across several adjacent XML `<div>` elements (e.g., a numbered "1." div and a "1.1" sub-div, or a publisher-added author name block). The pipeline detects these and merges them into one coherent introduction block.

#### 2.4 Citation ID Extraction and Mapping

Inside the introduction text, every `<ref type="bibr">` XML tag is replaced with a Pandoc-style citation marker: `[@b5]`, `[@b12]`, etc. The ID (like `b5`) comes directly from the TEI XML's bibliography index. Multi-citations are joined: `[@b1; @b2; @b3]`.

For older PDFs where GROBID produces numeric citations like `[1,2–4]`, the pipeline maps those numbers back to TEI IDs using the bibliography order.

#### 2.5 Text Cleaning

The raw extracted text goes through extensive cleaning to remove garbage that leaked from the PDF layout:

- **Running headers and footers** — e.g., "60 Brown and Lowe", page numbers
- **Author/affiliation lines** — detected by patterns like "University, Morioka, Japan"
- **Journal boilerplate** — DOI lines, copyright notices, ORCID URLs, "IEEE preprint banner" text, "Downloaded on..." footers
- **Figure and table captions** — "Fig. 1. Caption text"
- **Keyword blocks** — "Keywords: deep learning, …"
- **Next-section leakage** — text from the section immediately after the introduction that accidentally got included (cut off using a set of known next-section names like "Related Work", "Methods", "Results")
- **OCR artefacts** — fixes broken paragraphs, jammed words, soft-hyphenated words split across lines

#### 2.6 PDF/OCR Fallback

If GROBID fails or returns no introduction text:

1. The pipeline tries to extract raw text from the PDF directly using three different extractors: **pdftotext** (if installed), **PyMuPDF (fitz)**, and **pdfminer.six** — it picks the best non-jammed result.
2. If the PDF is a scanned image (no embedded text), it triggers **OCR** (Optical Character Recognition):
   - First tries **ocrmypdf** (best quality, handles rotation and deskewing).
   - Falls back to **per-page column-split OCR** using PyMuPDF + Tesseract with 300 DPI rendering and automatic 2-column layout splitting.
3. The raw text is then sliced from the "INTRODUCTION" heading to the first next-section heading.

#### 2.7 Bibliography Collection

For each citation ID mentioned in the introduction, the script finds the corresponding bibliography entry in the TEI XML and stores: authors, title, venue/journal, year, DOI, and URL.

#### 2.8 Parallel Processing

Multiple PDFs are processed simultaneously using **joblib** (a Python parallelism library). You control how many PDFs are processed at once with `--n-jobs`. A semaphore limits how many requests are sent to GROBID simultaneously to avoid overloading it.

#### 2.9 Outputs of Stage 1

For each input folder `MyPapers/`, a sibling folder `MyPapers (introductions)/` is created containing:

| File                           | Contents                                                                                     |
| ------------------------------ | -------------------------------------------------------------------------------------------- |
| `introductions_index.csv`    | One row per PDF: file path, title, character count of intro, number of citations, any errors |
| `introductions_full.parquet` | Full data including the intro text and bibliography JSON (requires `--parquet` flag)       |
| `per_paper_md/<paper>.md`    | Individual Markdown file for each paper's introduction                                       |

---

### Stage 2 — Draft Synthesis

**Scripts:** `build_folders_drafts_tight_cite.py` (recommended) or `build_folder_drafts_flex_cite.py`

Stage 2 reads the `introductions_full.parquet` files produced in Stage 1 and synthesises a single coherent draft introduction from all the papers.

#### 2.10 Two Modes of Operation

**Mode A: Single (Planner) — no LLM needed**

The extractive path works entirely locally without any API calls:

1. **Paragraph bucketing** — Every paragraph from every introduction is classified into one of 7 thematic categories using keyword matching:

   - `background` — "overview", "in recent years", "has attracted", "related work"
   - `problem` — "challenge", "however", "remains difficult", "limitations of"
   - `data` — "dataset", "annotation", "GAN", "stable diffusion", "augmentation"
   - `method` — "we propose", "framework", "pipeline", "architecture"
   - `results` — "results show", "evaluate", "accuracy", "outperform"
   - `gap` — "to the best of our knowledge", "few studies", "underexplored"
   - `contrib` — "our contributions", "this work makes", "we introduce"
2. **MMR Selection** (Maximal Marginal Relevance) — Within each bucket, the most representative and diverse paragraphs are selected. MMR balances relevance (closeness to the centroid/average of all paragraphs) against redundancy (similarity to already-selected paragraphs). This is computed using SBERT embeddings (if `sentence-transformers` is installed) or TF-IDF vectors (fallback).
3. **Allocation** — Word-budget is allocated across buckets: background 20%, data 16%, method 22%, results 16%, problem 12%, gap 6%, contrib 8%.
4. **Stitching** — Selected paragraphs are ordered (background → problem → data → method → results → gap → contrib) and joined, stopping when the word budget is reached.

**Mode B: Map-Reduce-Synthesize — requires an LLM API key**

This is the high-quality path that produces fluent, original prose:

**MAP stage:** All introduction snippets (1–2 sentence fragments that carry citations) are packed into shards of roughly `--shard-words` words each. Each shard is sent to the LLM with a prompt asking it to write a short (~700 word) academic summary using only the evidence provided, keeping all inline citations. This summarises each chunk of the literature independently.

**REDUCE stage:** All the shard summaries are merged and sent to the LLM again, asking it to synthesise a single coherent ~600-word synopsis from all the summaries. This is the "distilled knowledge" of the whole corpus.

**SYNTHESIZE stage:** The synopsis plus the top-40 most diverse original snippets (selected by MMR) are combined into a final prompt instructing the LLM to write a brand-new 2–4 paragraph introduction of the target length, using only the provided facts and citation IDs. The model is forbidden from inventing facts or citations.

#### 2.11 Citation Safety (tight_cite vs flex_cite)

This is the key difference between the two Stage 2 scripts.

**`build_folders_drafts_tight_cite.py` (recommended):**

After the LLM generates text, every citation in the output is **verified and possibly removed** through a process called re-attribution:

1. For each output sentence that contains a citation like `[@b5]`, the pipeline finds the top-K most similar evidence sentences from the original corpus (using SBERT or TF-IDF similarity).
2. Only citation IDs that actually appear in those top-K evidence sentences are kept. IDs not supported by the retrieved evidence are removed.
3. A `fallback_keep_all` option: if no supported IDs are found, keep any ID that appears *anywhere* in the original evidence (so you never lose a real citation entirely).

This prevents the LLM from "hallucinating" citations — referencing papers it invented or misattributing claims to the wrong papers.

**`build_folder_drafts_flex_cite.py` (simpler):**

No re-attribution step. All citations the LLM produces are kept as-is. Faster, but less citation-safe.

#### 2.12 Token Budgeting

Every prompt sent to an LLM has a maximum length (the "context window"). The pipeline uses **tiktoken** (OpenAI's tokenizer) to count tokens precisely and pack evidence snippets to always stay within the model's context window:

- GPT-4.1 family: 1,000,000 token context, `o200k_base` encoding
- All others: 200,000 token context, `cl100k_base` encoding

The safety margin (2,000 tokens) is reserved for system prompts and response formatting.

#### 2.13 Diversity and Reproducibility Controls

**Evidence shuffling** — Before each LLM call, evidence snippets are randomly shuffled so that different runs produce different introductions.

**Evidence dropout** — A small percentage (default 15%) of snippets are randomly dropped before each LLM call, further increasing run-to-run diversity.

**Seeded runs** — If you supply `--seed 42`, runs become reproducible. With `--runs 3 --seed 42`, the three runs use seeds 42, 43, 44, guaranteeing you can regenerate the exact same output.

#### 2.14 BibTeX Generation

For every citation ID that appears in the final draft, the pipeline generates a BibTeX entry. It tries three methods in order:

1. **Local metadata** — if the TEI XML already had a `bibtex` or `raw_bibtex` field, use it verbatim.
2. **DOI content negotiation** — sends an HTTP request to `https://doi.org/<DOI>` with `Accept: application/x-bibtex`, which returns a BibTeX entry directly.
3. **Crossref lookup** — if no DOI is known, queries the Crossref API (`api.crossref.org/works`) using the paper title and first author's last name to find a DOI, then falls back to method 2.
4. **Local synthesis** — constructs a BibTeX entry from whatever metadata is available (authors, title, venue, year, pages, volume, number).

Retries with exponential backoff are used for rate-limited responses (HTTP 429) or server errors (HTTP 503).

---

## 3. Files in This Repository

```
Papers Introduction Assimilator/
│
├── README.md                               ← This guide
│
├── src/
│   ├── extract_intros_grobid_parallel.py   ← STAGE 1: Extract introductions from PDFs
│   ├── build_folders_drafts_tight_cite.py  ← STAGE 2 (recommended): Synthesise draft with citation verification
│   ├── build_folder_drafts_flex_cite.py    ← STAGE 2 (simpler): Synthesise draft, keep all LLM citations
│   ├── server_manager.py                   ← Helper: Start/stop GROBID Docker container automatically
│   ├── inspect_tei.py                      ← Debug utility: inspect a TEI XML file
│   │
│   ├── run_intros.ps1                      ← PowerShell launcher for Stage 1
│   └── build_folder_drafts.ps1             ← PowerShell launcher for Stage 2
│
└── Archive/                                ← Old/experimental versions (not used)
```

---

## 4. Prerequisites — What You Need to Install

### 4.1 Docker Desktop

GROBID runs inside Docker. Docker is like a self-contained virtual computer that runs GROBID for you without any complicated installation.

1. Download and install Docker Desktop from [docker.com](https://www.docker.com/products/docker-desktop/)
2. Open Docker Desktop and make sure it shows "Running" in the bottom left corner.
3. The pipeline will **automatically download and start GROBID** the first time you run it. No manual steps needed.

### 4.2 Python 3.10 or newer

Download from [python.org](https://www.python.org/downloads/). During installation, check "Add Python to PATH".

Verify installation by opening a terminal (Command Prompt or PowerShell) and typing:

```
python --version
```

### 4.3 Python Packages

Open a terminal and run:

```bash
pip install requests lxml pandas rapidfuzz scikit-learn joblib tqdm pyarrow
pip install PyMuPDF pytesseract pdfminer.six Pillow
pip install sentence-transformers tiktoken
pip install openai anthropic
```

**What each package does:**

| Package                   | Purpose                                                             |
| ------------------------- | ------------------------------------------------------------------- |
| `requests`              | Send HTTP requests to GROBID and Crossref                           |
| `lxml`                  | Parse TEI XML from GROBID                                           |
| `pandas`                | Store results in tables (DataFrames)                                |
| `pyarrow`               | Save/load Parquet files (efficient binary format)                   |
| `rapidfuzz`             | Fast fuzzy string matching (title similarity)                       |
| `scikit-learn`          | TF-IDF vectorizer for extractive ranking fallback                   |
| `joblib`                | Parallel PDF processing                                             |
| `tqdm`                  | Progress bars                                                       |
| `PyMuPDF` (fitz)        | Extract text from PDFs, render pages to images for OCR              |
| `pytesseract`           | Python wrapper for Tesseract OCR engine                             |
| `pdfminer.six`          | Alternative PDF text extractor                                      |
| `Pillow`                | Image processing for OCR                                            |
| `sentence-transformers` | SBERT embeddings for semantic similarity (optional but recommended) |
| `tiktoken`              | Count tokens for OpenAI models (context budget management)          |
| `openai`                | OpenAI API client (for GPT-4.1 synthesis)                           |
| `anthropic`             | Anthropic API client (for Claude synthesis)                         |

### 4.4 Tesseract OCR (optional, for scanned PDFs)

Only needed if you have image-only/scanned PDFs.

- **Windows:** Download installer from [github.com/UB-Mannheim/tesseract/wiki](https://github.com/UB-Mannheim/tesseract/wiki). Install and note the path (usually `C:\Program Files\Tesseract-OCR\tesseract.exe`). The pipeline detects this path automatically.
- **macOS:** `brew install tesseract`
- **Linux:** `sudo apt install tesseract-ocr`

### 4.5 API Keys (for LLM synthesis only)

If you want to use the LLM synthesis path (Stage 2 with `--synthesize`), you need an API key.

**OpenAI:** Create an account at [platform.openai.com](https://platform.openai.com/), create an API key, and set the environment variable:

```powershell
# Windows PowerShell (run before the script, or add to your profile)
$env:OPENAI_API_KEY = "sk-..."
```

**Anthropic:** Create an account at [console.anthropic.com](https://console.anthropic.com/), create an API key, and set:

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."
```

---

## 5. Quick-Start Guide (Step-by-Step)

> **Note:** All scripts are in the `src` folder. Run every command in this guide from there. In a terminal opened at the project root, first run:
>
> ```
> cd src
> ```

### Step 1: Prepare your PDF folder

Put all your PDF papers into one or more folders. For example:

```
E:\MyPapers\Crack Detection\
    paper1.pdf
    paper2.pdf
    ...
```

### Step 2: Run Stage 1 — Extract Introductions

**Option A: Edit and run the PowerShell script (easiest)**

1. Open `run_intros.ps1` in Notepad or VS Code.
2. Change `$Inputs` to point to your folder(s):

   ```powershell
   $Inputs = @(
     "E:\MyPapers\Crack Detection"
   )
   ```
3. Change `$OutDir` to where you want outputs:

   ```powershell
   $OutDir = "E:\MyPapers\Outputs"
   ```
4. Right-click on `run_intros.ps1` → "Run with PowerShell".

   *(If PowerShell says "cannot be loaded because running scripts is disabled", open PowerShell as Administrator and run: `Set-ExecutionPolicy RemoteSigned`)*

**Option B: Run directly from terminal**

```bash
python extract_intros_grobid_parallel.py \
  --inputs "E:\MyPapers\Crack Detection" \
  --outdir "E:\MyPapers\Outputs" \
  --n-jobs 4 \
  --parquet
```

**What happens:**

- Docker starts GROBID automatically (first run downloads ~2GB image — wait a few minutes)
- Each PDF is processed in parallel (4 at a time with `--n-jobs 4`)
- A folder `E:\MyPapers\Outputs\Crack Detection (introductions)\` is created
- Progress is shown with a progress bar

### Step 3: Verify Stage 1 output

Open `introductions_index.csv` in Excel. You should see one row per PDF with:

- `title` — the paper title extracted from the PDF
- `intro_chars` — length of the extracted introduction (0 means extraction failed)
- `num_cites_in_intro` — number of citations found in the introduction
- `error` — any error message (blank = success)

### Step 4: Run Stage 2 — Synthesise Draft

**Option A: Edit and run the PowerShell script (easiest)**

1. Open `build_folder_drafts.ps1` in Notepad or VS Code.
2. Change `$OutDir` to match where Stage 1 wrote its output:
   ```powershell
   $OutDir = "E:\MyPapers\Outputs"
   ```
3. Set your desired word count:
   ```powershell
   $MaxWords = 1500
   ```
4. To use LLM synthesis, set `$Synthesize = $true` and make sure your API key is set.
5. Right-click → "Run with PowerShell".

**Option B: Run directly (extractive mode — no API key needed)**

```bash
python build_folders_drafts_tight_cite.py \
  --outdir "E:\MyPapers\Outputs" \
  --max-words 1200 \
  --mode mapreduce
```

**Option C: Run with LLM synthesis**

```bash
python build_folders_drafts_tight_cite.py \
  --outdir "E:\MyPapers\Outputs" \
  --max-words 1500 \
  --synthesize \
  --llm-provider openai \
  --llm-model gpt-4.1-mini \
  --mode mapreduce \
  --runs 3
```

### Step 5: Read your draft

Open the output file (e.g., `draft_introduction.md`) in any Markdown viewer, VS Code, or copy into Word/Overleaf.

The file contains:

- The synthesised draft introduction with `[@b5]` style citations
- A `## References` section listing all cited papers in readable format
- BibTeX blocks (one per cited paper) that you can copy into your `.bib` file

---

## 6. Detailed Script Reference

### `extract_intros_grobid_parallel.py`

The Stage 1 workhorse. Processes PDFs in parallel and extracts introductions.

#### Command-line Arguments

| Argument                 | Default                   | Description                                                                                          |
| ------------------------ | ------------------------- | ---------------------------------------------------------------------------------------------------- |
| `--inputs`             | *(required)*            | One or more input directories to scan for PDFs (recursive). Use multiple space-separated paths.      |
| `--outdir`             | *(required)*            | Parent output directory. Each input folder gets a sub-folder named `<FolderName> (introductions)`. |
| `--grobid-url`         | `http://localhost:8070` | Base URL for GROBID. Change if GROBID is on a different machine.                                     |
| `--md-draft`           | `draft_introduction.md` | Filename for the quick extractive draft written after Stage 1.                                       |
| `--n-jobs`             | `2`                     | Number of PDFs to process in parallel. Start with 2–4; more may overload GROBID.                    |
| `--parquet`            | off                       | Also write a Parquet file (needed for Stage 2).**Always use this flag.**                       |
| `--strict-intro`       | off                       | Only accept sections whose heading is exactly "Introduction". Rejects variants like "Overview".      |
| `--max-retries`        | `3`                     | How many times to retry a GROBID request if it fails.                                                |
| `--backoff-s`          | `1.0`                   | Seconds to wait between retries (linear backoff: 1s, 2s, 3s, ...).                                   |
| `--grobid-concurrency` | `2`                     | Maximum simultaneous HTTP requests to GROBID. Keep low (2–4) to avoid crashing GROBID.              |
| `--debug-dump-tei`     | off                       | Save raw TEI XML files in a `tei_dump/` sub-folder for debugging.                                  |

#### Example

```bash
python extract_intros_grobid_parallel.py \
  --inputs "C:\Papers\Set1" "C:\Papers\Set2" \
  --outdir "C:\Papers\Output" \
  --n-jobs 4 \
  --parquet \
  --grobid-concurrency 2
```

#### Key Internal Functions

**`grobid_process(pdf, url)`** — Sends the PDF to GROBID's `/api/processFulltextDocument` endpoint. If that fails with an HTTP error, retries with `/api/processHeaderDocument` (lighter call that at least gets title/authors). Returns a parsed lxml Element tree.

**`extract_intro_and_cites(tei_root, strict_intro)`** — Orchestrates the cascade of introduction detection strategies (exact match → variant match → fallback div → abstract fallback).

**`find_intro_div(tei_root, strict)`** — Searches only top-level `<body>/<div>` elements for the Introduction heading. Never matches headings like "Crack Introduction" (no substring matching).

**`extract_intro_from_pdf(pdf_path, tei_root)`** — Hard fallback. Extracts raw text using pdftotext/PyMuPDF/pdfminer, triggers OCR if needed, then slices from "INTRODUCTION" heading to the next section heading.

**`clean_intro_text(text)`** — Removes ~20 categories of noise: headers, footers, captions, affiliation lines, boilerplate, etc.

**`parse_biblstruct(bibl)`** — Parses one TEI `<biblStruct>` element into a Python dict with keys: id, authors, title, venue, year, doi, url.

**`process_one_pdf(...)`** — Worker function that runs for each PDF in parallel. Calls GROBID, extracts intro and bib, always tries PDF/OCR fallback if the intro is empty.

---

### `build_folders_drafts_tight_cite.py`

Stage 2 with citation re-attribution (recommended). Takes `introductions_full.parquet` files and synthesises a draft.

#### Command-line Arguments

| Argument              | Default                   | Description                                                                                                                |
| --------------------- | ------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `--outdir`          | *(required)*            | Same directory as Stage 1 output. Looks for `* (introductions)` sub-folders.                                             |
| `--md-draft`        | `draft_introduction.md` | Output filename for the draft. Written inside each `(introductions)` folder.                                             |
| `--inputs`          | *(all)*                 | Restrict to specific folder names (without the `(introductions)` suffix).                                                |
| `--max-words`       | `900`                   | Target word count for the draft.                                                                                           |
| `--synthesize`      | off                       | Enable LLM synthesis. Without this flag, uses extractive (local) mode.                                                     |
| `--llm-provider`    | `openai`                | LLM provider:`openai` or `anthropic`.                                                                                  |
| `--llm-model`       | `gpt-4.1-mini`          | Model name. Examples:`gpt-4.1`, `gpt-4.1-mini`, `claude-opus-4-6`, `claude-sonnet-4-6`.                            |
| `--llm-max-tokens`  | `1200`                  | Maximum tokens for LLM response. Automatically scaled with `--max-words`.                                                |
| `--llm-temperature` | `0.2`                   | Randomness of LLM output. 0.0 = deterministic, 1.0 = very creative.                                                        |
| `--mode`            | `single`                | `single` = planner/extractive path. `mapreduce` = hierarchical LLM pipeline (better quality).                          |
| `--shard-words`     | `2500`                  | Approx. words per shard in the MAP stage.                                                                                  |
| `--map-words`       | `700`                   | Target words for each MAP-stage shard summary.                                                                             |
| `--reduce-words`    | `600`                   | Target words for the REDUCE-stage synopsis.                                                                                |
| `--runs`            | `1`                     | Generate this many independent draft files per folder (numbered:`_1`, `_2`, ...).                                      |
| `--seed`            | `None`                  | Integer seed for reproducibility. Per-run seed = seed + (run_number - 1).                                                  |
| `--fallback-cites`  | `False`                 | If `True`, keep any citation ID that exists anywhere in evidence when re-attribution finds no match.                     |
| `--bib-source`      | `web`                   | `local` = use metadata from parquet only. `web` = fetch BibTeX via DOI/Crossref. `local-then-web` = try local first. |
| `--mailto`          | `your@email.com`        | Email address sent in Crossref API headers (required for polite API use).                                                  |

#### Key Internal Functions

**`assemble_markdown_draft(rows, max_words, synthesize, llm_cfg)`** — Single-path synthesis (used with `--mode single`). Buckets paragraphs, runs MMR selection per bucket, stitches result.

**`assemble_markdown_draft_mapreduce(rows, max_words, ...)`** — Map-reduce-synthesize pipeline. Converts introductions to snippets, shards them, runs MAP summaries, REDUCE synopsis, final SYNTHESIZE call.

**`_reattribute_citations(body_md, evidence_snippets, top_k, fallback_keep_all)`** — The citation verifier. For each output sentence, retrieves top-k most similar evidence sentences and keeps only citation IDs found in those sentences.

**`_Similarizer`** — A robust similarity class. Tries SBERT → word TF-IDF → char TF-IDF → RapidFuzz → constant, selecting the best available backend automatically.

**`_mmr_select(paras, k, lambda_)`** — Maximal Marginal Relevance selection. Iteratively picks the paragraph that maximises `λ × relevance - (1-λ) × max_similarity_to_selected`. Default `lambda_=0.72` balances quality and diversity.

**`_bibtex_from_meta(cid, meta, bib_source, mailto)`** — Generates BibTeX for one reference. Tries verbatim stored BibTeX, then web (DOI negotiation + Crossref), then local synthesis.

**`_bucket_for_para(p)`** — Classifies a paragraph into one of 7 section categories using keyword matching and regex patterns.

**`pack_to_token_budget(snippets, budget_tokens, encoder_name)`** — Greedily includes snippets until the token budget is exhausted, ensuring prompts never exceed the model's context window.

---

### `build_folder_drafts_flex_cite.py`

Identical to `build_folders_drafts_tight_cite.py` except:

- **No `_reattribute_citations` step** — all citations produced by the LLM are kept without verification.
- **No `fallback_keep_all` parameter.**
- Slightly simpler and faster.
- **Use when:** you trust the LLM to produce correct citations, or when you want faster iteration and will manually check citations later.

All command-line arguments are the same except `--fallback-cites` is absent.

---

### `server_manager.py`

A helper module imported by `extract_intros_grobid_parallel.py`. You never run this directly. It provides:

#### Functions

**`ensure_server_running(extractor_type, url_or_host, port, **kwargs)`** — Top-level convenience function. Pass `extractor_type='grobid'` and a URL; it checks if the server responds, and if not, starts it via Docker.

**`start_grobid_server(host, port, image, java_xmx, wait_seconds)`** — Starts the GROBID Docker container:

1. Checks if GROBID is already responding at `http://host:port/api/isalive`.
2. If not, looks for an existing container using `docker ps`.
3. If an existing container has no published ports, stops and relaunches it.
4. Runs `docker run -d --rm -p {port}:8070 -e JAVA_OPTS=-Xmx{java_xmx} lfoppiano/grobid:0.8.0`.
5. Waits up to `wait_seconds` seconds for the health endpoint to respond.

**`stop_grobid_server(image)`** — Stops the running GROBID container by ancestor image name.

**`is_server_running(host, port, extra_paths, timeout)`** — Sends GET requests to `http://host:port/` and any additional paths. Returns True if any returns HTTP 200.

**`docker_available()`** — Checks if `docker --version` succeeds (Docker is installed and accessible).

**`parse_host_port_from_url(url, default_port)`** — Parses a URL like `http://localhost:8070` or bare `localhost:8070` into `(host, port)`.

**`setup_server_cleanup()`** — Registers an `atexit` hook so GROBID is stopped automatically when the Python process exits.

**GROBID Docker Image:** `lfoppiano/grobid:0.8.0` (pinned version for reproducibility)

---

### `inspect_tei.py`

A tiny debug utility. Useful when a PDF's introduction is not extracted correctly and you want to look inside the TEI XML file.

#### Usage

```bash
python inspect_tei.py path\to\paper.tei.xml
```

**What it shows:**

1. All section headings found in the body of the document (pipe-separated).
2. The heading of the first body `<div>` element.
3. The length (character count) of the first `<div>` text.
4. The first 400 characters of that first `<div>`.

#### When to Use It

If a paper's row in `introductions_index.csv` shows `intro_chars = 0`:

1. Enable `--debug-dump-tei` in Stage 1 to dump raw TEI XML.
2. Find the `.xml` file in `tei_dump/` inside the `(introductions)` folder.
3. Run `inspect_tei.py` on it to see what section headings GROBID found.
4. If the introduction heading is something unusual (e.g., "Background"), add it to `INTRO_NAMES` in `extract_intros_grobid_parallel.py`.

---

## 7. PowerShell Scripts Reference

### `run_intros.ps1`

Launches Stage 1 (`extract_intros_grobid_parallel.py`). Edit the settings at the top of the file before running.

#### Configuration Variables

```powershell
$Inputs = @(
  "E:\Papers\Topic1",
  "E:\Papers\Topic2"
)
```

**`$Inputs`** — List of folders containing your PDFs. Each folder gets its own `(introductions)` output folder. Use full absolute paths. Paths with spaces are automatically handled by the `@()` array syntax.

```powershell
$OutDir = "E:\Papers\Output"
```

**`$OutDir`** — Where all output folders will be created.

```powershell
$GrobidUrl = "http://localhost:8070"
```

**`$GrobidUrl`** — Address of the GROBID server. Leave as default unless you are running GROBID on a different computer.

```powershell
$MdDraft = "draft_introduction.md"
```

**`$MdDraft`** — Filename for the quick extractive draft produced at the end of Stage 1.

```powershell
$NJobs = 4
```

**`$NJobs`** — Number of PDFs to process simultaneously. A good starting value is 2–4.

```powershell
$ExtraFlags = @("--parquet", "--debug-dump-tei")
```

**`$ExtraFlags`** — Additional flags passed to the Python script. `--parquet` is **required** for Stage 2 to work. `--debug-dump-tei` saves raw XML files for debugging (safe to remove).

#### How It Works

The script:

1. Checks that Python is installed and the `.py` script exists.
2. Tries to ping GROBID; shows a warning if it is not yet up (the Python script will start it automatically).
3. Creates the output directory if it does not exist.
4. Builds the argument list and calls `python extract_intros_grobid_parallel.py @ArgsList`.

#### Running the Script

```powershell
# From the folder containing the script:
.\run_intros.ps1

# Or from anywhere:
& "C:\path\to\run_intros.ps1"
```

---

### `build_folder_drafts.ps1`

Launches Stage 2 (`build_folders_drafts_tight_cite.py` or `build_folder_drafts_flex_cite.py`). Edit the settings at the top.

#### Configuration Variables

```powershell
$OutDir = "E:\Papers\Output"
```

**`$OutDir`** — The same directory you used for `$OutDir` in `run_intros.ps1`. Stage 2 looks inside it for `* (introductions)` sub-folders.

```powershell
$MdDraft = "introduction_draft_flexcite.md"
```

**`$MdDraft`** — Name of the output draft file. Useful to use different names when experimenting with different settings.

```powershell
$Inputs = @()
```

**`$Inputs`** — Leave empty (`@()`) to process all `(introductions)` folders. Or list specific folder base names to process only those:

```powershell
$Inputs = @("Crack Detection", "Defect Segmentation")
```

```powershell
$MaxWords = 2000
```

**`$MaxWords`** — Target word count for the output draft. 900 is a short intro; 1500–2000 is a full intro.

```powershell
$Synthesize = $true
```

**`$Synthesize`** — Set to `$true` to use LLM synthesis (requires API key). Set to `$false` for local extractive synthesis (no API key needed, but lower quality).

```powershell
$LlmProvider = "openai"
$LlmModel    = "gpt-4.1-mini"
```

**`$LlmProvider` / `$LlmModel`** — Choose your LLM. Options:

- `openai` / `gpt-4.1-mini` — fast and cheap, good quality
- `openai` / `gpt-4.1` — slower and more expensive, best quality
- `anthropic` / `claude-sonnet-4-6` — alternative; requires Anthropic API key

```powershell
$LlmMaxTokens   = 1200
$LlmTemperature = 0.2
```

**`$LlmMaxTokens`** — Minimum token budget for the LLM response. The script scales this up automatically with `$MaxWords`. Keep at 1200 unless you have very specific needs.

**`$LlmTemperature`** — How creative the LLM is. 0.0 = very deterministic. 0.2–0.4 = slight variation while staying factual. Avoid values above 0.5 for academic writing.

```powershell
$Mode        = "mapreduce"
$ShardWords  = 2500
$MapWords    = 700
$ReduceWords = 600
```

**`$Mode`** — `mapreduce` for the full hierarchical pipeline (recommended). `single` for the simpler planner path.

**`$ShardWords`** — How many words of evidence go into each MAP shard. Larger = fewer LLM calls but less diversity. Default 2500 is good.

**`$MapWords`** — Target length for each MAP shard summary. Scales automatically with `$MaxWords`.

**`$ReduceWords`** — Target length for the REDUCE synopsis. Scales automatically with `$MaxWords`.

```powershell
$Runs = 3
$Seed = "None"
```

**`$Runs`** — Generate this many draft files per folder. Files are named `draft_introduction_1.md`, `draft_introduction_2.md`, etc. Useful for picking the best version.

**`$Seed`** — Set to an integer (e.g., `42`) for reproducible runs. Leave as `"None"` for random variation each time.

```powershell
$Fallback_cites = $true
```

**`$Fallback_cites`** — Only relevant for `build_folders_drafts_tight_cite.py`. If `$true`, keeps citations that appear anywhere in the evidence even when the top-K similarity search finds no match.

```powershell
$PyScript = "build_folders_drafts_tight_cite.py"
```

**`$PyScript`** — Switch between `build_folders_drafts_tight_cite.py` (citation verification) and `build_folder_drafts_flex_cite.py` (no verification).

#### Running the Script

Before running, ensure your API key is set in the same PowerShell window:

```powershell
$env:OPENAI_API_KEY = "sk-..."
.\build_folder_drafts.ps1
```

---

## 8. Output Files Explained

### After Stage 1

For each input folder `FolderName/`, the following is created under `--outdir`:

```
FolderName (introductions)/
├── introductions_index.csv        ← Summary table (open in Excel)
├── introductions_full.parquet     ← Full data for Stage 2 (binary, not human-readable)
├── per_paper_md/
│   ├── paper1.md                  ← Individual intro + references for paper1.pdf
│   ├── paper2.md
│   └── ...
└── tei_dump/                      ← Only if --debug-dump-tei was used
    ├── paper1.raw.xml
    └── ...
```

**`introductions_index.csv` columns:**

| Column                 | Meaning                                                                                         |
| ---------------------- | ----------------------------------------------------------------------------------------------- |
| `file`               | Full path to the PDF                                                                            |
| `title`              | Paper title extracted by GROBID                                                                 |
| `intro_chars`        | Character count of the extracted introduction (0 = failed)                                      |
| `num_cites_in_intro` | Number of `[@id]` citation markers found                                                      |
| `section_heads`      | All section headings found, pipe-separated                                                      |
| `error`              | Error message if something went wrong                                                           |
| `warn`               | Non-fatal warnings (e.g., "intro:pdf_fallback" means GROBID failed and PDF extraction was used) |

### After Stage 2

Inside each `FolderName (introductions)/` folder:

```
draft_introduction.md              ← The synthesised draft
introduction_draft_1.md            ← If --runs 3 was used
introduction_draft_2.md
introduction_draft_3.md
```

**Structure of the draft file:**

```markdown
# Draft Introduction

[Synthesised introduction text with [@b5] citation markers...]

## References

[b5] Author Name et al., "Paper Title", Journal Name, 2023, doi:10.1234/...
[b12] Other Author, "Another Title", Conference, 2022

[b5]:
@article{b5,
  author = {Name, Author},
  title = {Paper Title},
  journal = {Journal Name},
  year = {2023},
  doi = {10.1234/...},
}

[b12]:
@inproceedings{b12,
  ...
}
```

---

## 9. Configuration Knobs and Tuning Tips

### Getting More Papers' Introductions Extracted

- If `intro_chars` is 0 for many papers, try removing `--strict-intro` (already off by default) to allow variant headings.
- Check the `section_heads` column — if papers have unusual section names (e.g., "Preamble", "Motivation"), add them to `INTRO_NAMES` in `extract_intros_grobid_parallel.py`.
- For scanned PDFs, ensure Tesseract is installed (see §4.4).
- Use `--debug-dump-tei` and `inspect_tei.py` to diagnose specific papers.

### Getting Longer / Shorter Drafts

- Increase `--max-words` (e.g., 2000 for a full introduction, 500 for a brief summary).
- The script enforces a minimum of `max_words × 0.90` words; if the LLM produces less, it automatically tries to extend.

### Generating Multiple Diverse Drafts

```powershell
$Runs = 5
$Seed = "None"  # random variation each run
```

Or for reproducible versions:

```powershell
$Runs = 5
$Seed = 100  # produces runs with seeds 100, 101, 102, 103, 104
```

### Reducing API Costs

- Use `gpt-4.1-mini` instead of `gpt-4.1` (much cheaper, almost as good for this task).
- Use `--mode single` instead of `--mode mapreduce` (fewer API calls, lower quality).
- Reduce `--max-words` to 800–1000.
- Set `--runs 1`.
- Use extractive mode (no `--synthesize`) for free local synthesis.

### Fixing Citation Quality

If the draft has too few citations (all were stripped by re-attribution):

- Set `--fallback-cites True` in `build_folders_drafts_tight_cite.py` — keeps citations that appear anywhere in evidence.
- Or switch to `build_folder_drafts_flex_cite.py` which keeps all LLM citations.

If the draft has wrong/hallucinated citations:

- Stay with `build_folders_drafts_tight_cite.py` with `--fallback-cites False`.
- Reduce LLM temperature to `0.1`.

### BibTeX Quality

- Use `--bib-source web` (default) to fetch real BibTeX from DOI/Crossref.
- Provide `--mailto your@email.com` with your real email — Crossref gives priority to polite API users.
- Use `--bib-source local` if you have no internet access or want speed.

---

## 10. Troubleshooting

**"Docker not available" / GROBID won't start**

- Open Docker Desktop and wait for it to show "Running".
- If Docker is running but GROBID fails, try pulling the image manually: `docker pull lfoppiano/grobid:0.8.0`

**"No '(introductions)' folders found under outdir"**

- Make sure Stage 1 ran successfully and `--parquet` was used.
- Check that `$OutDir` in `build_folder_drafts.ps1` matches `$OutDir` in `run_intros.ps1`.

**LLM produces text shorter than expected**

- The script automatically tries one extension call if the output is more than 50 words below the minimum.
- Try increasing `--llm-max-tokens` to 2400 or more.
- Try a more capable model (`gpt-4.1` instead of `gpt-4.1-mini`).

**"OPENAI_API_KEY not found" / API errors**

- Set the environment variable before running: `$env:OPENAI_API_KEY = "sk-..."`
- Or add it permanently in Windows System Environment Variables.

**Very slow Stage 1**

- Increase `--n-jobs` (e.g., 8) if your machine has enough RAM (each GROBID request uses ~1–2 GB).
- Ensure GROBID has enough memory: increase `java_xmx` to `"6g"` in `server_manager.py` or set `$ExtraFlags = @("--parquet")` without other flags.

**Citations show as `[@b5]` instead of `[1]` or `(Smith, 2023)`**

- This is the internal citation format. When you paste into LaTeX, replace `[@b5]` with `\cite{b5}` and use the BibTeX blocks provided at the bottom of the draft file.

**Stage 1 produces `warn = intro:pdf_fallback` for many papers**

- This means GROBID's structured XML didn't have an Introduction section, so the pipeline fell back to raw PDF text extraction. The introduction may be shorter or have fewer citations. This is normal for older/scanned papers.

---

## 11. Glossary

| Term                                    | Meaning                                                                                                                       |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| **GROBID**                        | GeneRation Of BIbliographic Data — open-source tool that parses academic PDFs into structured XML                            |
| **TEI XML**                       | Text Encoding Initiative XML — standard format for structured academic text with metadata                                    |
| **BibTeX**                        | A reference format used in LaTeX documents (`.bib` files)                                                                   |
| **DOI**                           | Digital Object Identifier — a permanent link like `10.1016/j.eswa.2023.120123` that uniquely identifies a paper            |
| **SBERT / sentence-transformers** | A neural network model that converts sentences into numeric vectors capturing their meaning                                   |
| **TF-IDF**                        | Term Frequency–Inverse Document Frequency — a simpler word-statistics-based text similarity method                          |
| **MMR**                           | Maximal Marginal Relevance — an algorithm that selects diverse, relevant items from a pool                                   |
| **Parquet**                       | A binary file format for tabular data; efficient for large datasets                                                           |
| **Tiktoken**                      | OpenAI's library for counting "tokens" (word-pieces) consumed by their models                                                 |
| **Context window**                | The maximum amount of text a language model can process in one request                                                        |
| **Map-Reduce**                    | A pattern where large data is split into chunks (Map), each chunk is summarised, and then all summaries are combined (Reduce) |
| **Re-attribution**                | The process of verifying and removing hallucinated citations from LLM output by checking against source evidence              |
| **Inline citation**               | A `[@b5]` style marker in the text that refers to a bibliography entry                                                      |
| **Evidence snippets**             | Short 1–2 sentence fragments extracted from original papers that contain citation markers                                    |
| **Shard**                         | A chunk of evidence snippets packed together for one MAP-stage LLM call                                                       |
| **Semaphore**                     | A concurrency control mechanism that limits how many parallel operations can run simultaneously                               |
| **OCR**                           | Optical Character Recognition — converting a scanned image of text into machine-readable text                                |
| **Pandoc-style citation**         | The `[@key]` citation format used in Markdown/Pandoc documents                                                              |
| **Crossref**                      | A non-profit organisation that maintains DOI metadata for academic papers; provides a free API                                |
