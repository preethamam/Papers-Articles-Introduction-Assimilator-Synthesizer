# Milestones: Papers Introduction Assimilator v2

Progress towards v2.0. The full scope is in [REQUIREMENTS.md](REQUIREMENTS.md).

**Now:** Milestone 3 is next. Last updated: 2026-12-25.

| #  | Milestone         | Status      |
| -- | ----------------- | ----------- |
| 1  | Extraction test   | Done        |
| 2  | Extraction engine | Done        |
| 3  | References        | Not started |
| 4  | First GUI         | Not started |
| 5  | Drafting          | Not started |
| 6  | Edit and export   | Not started |
| 7  | Release           | Not started |

## 1. Extraction test

Find the best tool for reading introductions from PDFs.

- [x] Choose 20 test papers, including theses, scans and unusual layouts
- [x] Set up Docling, GROBID, PaddleOCR-VL and OvisOCR3
- [x] Write the scoring program
- [x] Time the tools with and without a GPU
- [x] Write rules that remove captions, tables, contact details and page headers
- [x] Write rules for missing or misplaced "Introduction" headings
- [x] Compare the tools on the first 10 checked papers
- [x] Choose the tools: PaddleOCR-VL, plus Docling for computers without a GPU
- [x] Check all 20 introductions by hand
- [x] Score all 20 papers (PaddleOCR-VL passes 20 of 20 after rule fixes)
- [x] Test the rules on 20 papers that were not used to write them (PaddleOCR-VL passed 17 of 20, and 20 of 20 after rule fixes)
- [x] Document the results in [EXTRACTION-RESULTS.md](EXTRACTION-RESULTS.md)

## 2. Extraction engine

Turn the test scripts into a reliable part of the app.

- [x] Extract full introductions from a folder of PDFs
- [x] Offer the Automatic, Best accuracy and Faster choices
- [x] Check the VLM's words against the text stored in the PDF, to catch invented words
- [x] Flag doubtful papers for review
- [x] Process papers in parallel (target: 50 papers in 5 to 10 minutes; about 8 minutes on one GPU)
- [x] Use every GPU, or 80% of the processor threads when there is no GPU
- [x] Run on a folder of 66 papers (58 ok, 8 to review, 0 failed)
- [x] Check 17 of those papers by hand (16 correct, including all 10 picked at random from those marked ok; the other one was flagged and is now fixed)

## 3. References

Fix the wrong citations in v1.

- [ ] Give every reference an ID that is unique across the project
- [ ] Merge duplicate references
- [ ] Complete reference details by online lookup
- [ ] Link each sentence to the works it cites

## 4. First GUI

- [ ] Open a folder of papers and follow the progress
- [ ] Review introductions beside the PDF
- [ ] Try a basic installer

## 5. Drafting

- [ ] Connect to online models through OpenRouter
- [ ] Show the estimated cost before each run
- [ ] Generate 3 to 5 drafts from the papers and the user's prompt, for at most $3 to $5 in total
- [ ] Tune drafts with follow-up prompts, with a separate spending limit
- [ ] Match the author's writing style
- [ ] Check every citation against its source
- [ ] Add a mode that works without an LLM

## 6. Edit and export

- [ ] Edit drafts and save the changes
- [ ] Review citations
- [ ] Export to LaTeX (`.tex` with `.bib`) and Word (`.docx`)

## 7. Release

- [ ] Combine drafts from several subjects
- [ ] Build installers for Windows, macOS and Linux
- [ ] Test accuracy on at least 100 papers (target: 98%)
- [ ] Release `v2.0.0`
