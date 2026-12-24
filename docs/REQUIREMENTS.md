# Requirements: Papers Introduction Assimilator v2

## 1. Goal

A lightweight app with a graphical interface that turns a folder of research papers into a well-written, correctly cited draft introduction, ready to paste into LaTeX or Word.

v2 must fix three problems in v1:

1. **Extraction:** introduction extraction was about 86% accurate, and some text was missing.
2. **Citations:** references were attached to the wrong sentences.
3. **Ease of use:** v1 needs a terminal and Python knowledge.

**Success means:** a user with no programming experience can go from a folder of 50 PDFs to a cited draft without opening a terminal.

## 2. Users

- The author, lab members, and anyone in academia and research, from beginners to professors.
- Most are not comfortable with Python or a terminal.
- Most do not have a powerful GPU.
- Platforms: Windows, macOS and Linux.

## 3. The app

- **Type:** a local app that opens in the user's web browser.
- **Project size:** designed for up to 500 papers per project. A user can have many projects on different subjects.

### Workflow

1. Open a folder of PDFs on one subject.
2. Extract the introduction from each paper.
3. Review any papers flagged as doubtful.
4. Generate several draft introductions with correct citations.
5. Optionally combine drafts from several subjects into 1 to N final introductions.
6. Edit the chosen draft, check its citations, and export it.

### Screens

| Screen                     | What the user sees and does                                    |
| -------------------------- | -------------------------------------------------------------- |
| Navigation bar             | Open projects and import folders of papers                     |
| Paper viewer               | Read individual PDFs                                           |
| Statistics and metadata    | See the metadata and extraction status of every paper          |
| Extraction                 | Start extraction, follow a progress bar, review flagged papers |
| Draft synthesis            | Read, inspect and edit drafts                                  |
| Final drafts               | Compare the 1 to N final introductions                         |
| Citation review and export | Check each citation against its source, then export            |

## 4. Requirements for v2.0

### Extraction

- Handle single-column and double-column layouts, unusual title pages, and scanned papers.
- Correctly extract at least 98% of introductions on a hand-checked test set. "Correct" means the full introduction, with no missing text and no text from other sections.
- Flag doubtful extractions for the user to review. Never fail silently.
- Use fast text extraction first, and a vision language model (VLM) only for pages that need it.
- Work without a GPU. The VLM can run locally or online.
- Process papers in parallel. Target: 50 papers in 5 to 10 minutes.

### Citations

- Give every reference an ID that is unique across the whole project. v1 reused IDs such as `b0` in every paper, which mixed up references.
- Merge entries for the same work when several papers cite it.
- Cite both the collected papers and the works they cite, and label the two kinds separately.
- Check every citation against its source text. Show the user any that are not supported.
- Offer two modes: **tight** (remove unsupported citations) and **flexible** (keep them, but mark them).
- Build an accurate BibTeX bibliography, using online lookup. Never invent reference details.

### Drafting

- Produce 3 to 5 versions per run, with an adjustable length (default 1,500 to 2,500 words).
- Write coherent, natural academic prose that matches the style of the author's five or samples published papers.
- Offer a mode without an LLM, which selects sentences from the papers and needs no API key.
- Let the user edit drafts. Save the edits and take them into account in later generations.
- Process several folders in one run.

### Models, cost and privacy

- Connect to online models through OpenRouter.
- Cost at most $3 to $5 **in total** for a run of 3 to 5 versions.
- Show an estimated cost before each run.
- Prefer local processing. Sending paper text online is allowed when it improves quality.
- Keep API keys out of project files and Git.

### Projects and export

- Save projects and reopen them later.
- Export to LaTeX (`.tex` with `.bib`) and Word (`.docx`) with a complete bibliography.

### Other

- Start without a terminal. Docker is optional, for experts only.
- Keep the PowerShell launchers for expert users.
- English papers only.
- Use only free components whose licences suit the way the app will be shared.

## 5. Not in v2.0

Planned for later versions:

- Input from DOCX, BibTeX, DOI or Zotero
- Direct connections to other AI providers, and local models for drafting
- Export to Markdown and PDF
- A wide choice of citation styles

Not planned:

- A hosted website or user accounts
- Papers in languages other than English

## 6. Schedule

Target: a working v2.0 in 3 to 4 weeks, built in small milestones.

## 7. Test material

- Four folders with 148 papers in total, already processed by v1.
- Six v1 drafts with acceptable text but wrong citations.
- Five published papers as style references.

File locations are in `docs/local/TEST-MATERIAL.md`, which is not tracked by Git. Never commit papers to the repository.

Check first: in v1's results, 12 introductions are under 1,500 characters and 14 have no citations.

## 8. Open questions

- Which GUI framework should the app use?
- Which VLM should be used, both locally and online?
- Which citation style should the Word export use in v2.0?
- How will users without Python install and start the app?
- Can the 5 to 10 minute target be met on a computer without a GPU, especially for scanned papers?
- What licence should this project have? v1 uses PyMuPDF, which is AGPL or commercial.
