# Extraction test results

How accurately can v2 extract the introduction from a research paper? We tested four free tools on 40 papers, checked by a person against the PDFs in December 2026.

## Summary

- **PaddleOCR-VL was the most accurate tool.** On 20 new papers, picked at random and not used to write the rules, it extracted 17 of 20 introductions correctly (85%).
- The three failures came from our clean-up rules, not from misread text. After fixing them, the reviewer accepted all 20.
- **v2 uses PaddleOCR-VL**, plus Docling for computers without a GPU.
- The target for v2.0 is 98%. It has not been shown yet: with 20 papers, a result of 85% could mean a true accuracy of anywhere from about 64% to 95%.

## How we tested

| | First set | New set |
|---|---|---|
| **Papers** | 20, chosen to include theses, scans and unusual layouts | 20, picked at random from the 127 remaining papers |
| **Purpose** | Compare the tools and write the rules | Test the finished rules on unseen papers |
| **Correct answer** | The full introduction, corrected by hand | PaddleOCR-VL's text, accepted by a person who checked the start and end and skimmed the middle |
| **Tools** | PaddleOCR-VL-1.8, OvisOCR3, Docling 2.159.2, GROBID 0.9.1 (CRF) | PaddleOCR-VL-1.8, Docling 2.159.2 |

Every tool's output went through the same two steps: cut out the introduction, then remove captions, tables, contact details, publisher notices and page headers.

**What we measured**

- **Found:** the share of the correct words that the tool extracted, in the right order.
- **Clean:** the share of the extracted words that belong in the introduction.
- **Citations:** the share of citation markers found, such as `[12]` or `(Smith, 2020)`.
- **Pass:** found at least 99%, clean at least 98% and citations at least 98%.

Line breaks, capital letters and the type of dash or hyphen are ignored.

## Quantitative results

### New set: 20 unseen papers

The rules were frozen before this test, so this is the fairest estimate of real accuracy.

| Tool | Passed | Found | Clean | Citations |
|---|---|---|---|---|
| **PaddleOCR-VL** | 17 of 20 | 99.6% | 99.5% | 100.0% |
| **Docling** | 12 of 20 | 99.8% | 96.4% | 100.0% |

The correct answers for this set began as PaddleOCR-VL's own text, which favours that tool slightly over Docling.

### First set: 20 papers used to write the rules

| Tool | Passed without clean-up | Passed at first scoring | Passed after final fixes | Found | Clean | Citations |
|---|---|---|---|---|---|---|
| **PaddleOCR-VL** | 13 of 20 | 18 of 20 | 20 of 20 | 99.9% | 99.9% | 100.0% |
| **OvisOCR3** | 4 of 20 | 16 of 20 | 18 of 20 | 99.9% | 98.8% | 100.0% |
| **Docling** | 7 of 20 | 13 of 20 | 15 of 20 | 99.5% | 98.7% | 100.0% |
| **GROBID** | 4 of 20 | 5 of 20 | 5 of 20 | 53.8% | 56.5% | 58.2% |

Found, clean and citations are averages after the final fixes. The fixes were made after seeing the answers, so the final column is higher than you should expect on other papers. GROBID was not run again for the final fixes.

### Speed

| Tool | With a GPU | Without a GPU |
|---|---|---|
| **PaddleOCR-VL** | 174 to 218 s for 20 papers | 60 s for one short paper (4 pages) |
| **OvisOCR3** | 262 s for 20 papers | 76 s for the same paper |
| **Docling** | 68 to 84 s for 20 papers | 260 s for 20 papers |
| **GROBID** | Not needed | 12.5 s for 20 papers |

Measured on a 16-core AMD Threadripper with one NVIDIA RTX A4500 (20 GB) per tool. Each tool reads only as many pages as it needs, and the number differs between tools. Some runs shared the computer, so treat these as rough figures.

## Qualitative results

### What each tool does well and badly

| Tool | Strengths | Weaknesses |
|---|---|---|
| **PaddleOCR-VL** | Correct reading order, very little unwanted text, reads poor scans | Can invent or silently correct words; slow without a GPU |
| **OvisOCR3** | As accurate as PaddleOCR-VL at reading words, reads poor scans | Keeps page headers, notices and abbreviation lists |
| **Docling** | Uses the PDF's own text, so it does not invent words; fast; works without a GPU | Sometimes repeats passages or merges publisher notices into paragraphs; weak on scans |
| **GROBID** | Fastest, no GPU | Often misses the introduction; cannot read scans |

### Examples

| Paper | What happened | What we did |
|---|---|---|
| First set, 17 | **Invented text.** At a page break, "substantial variability, is crucial" became "substantial variability, *may produce the same effect on the analysis of data*". The paper still passed the score. | Added a check that compares the output with the text stored in the PDF. The phrase is found, but not yet corrected. |
| First set, 20 | **Silent correction.** The 1967 original prints "physchology"; PaddleOCR-VL wrote "psychology". | Scanned papers will be flagged for review. |
| First set, 13 | **Wrong order.** Both VLMs placed "1. Introduction" after the introduction itself. | If the section is empty, the text above the heading is used. |
| First set, 15 and 16; new set, 08 and 16 | **No heading.** The introduction follows the abstract directly. | The abstract is skipped and the text is read up to the next main section. These papers will be flagged for review. |
| New set, 09 | **Lost sentence.** The last sentence sat under a figure and was removed as a caption. | The caption rule now keeps body text. |
| New set, 14 | **Repeated text.** Docling output about 400 words twice. | Not fixed yet. Repeated passages will be flagged. |

The check for invented text looked at runs of three or more words in the 38 papers that are not scans. It found the phrase above, one garbled formula and one publisher label that is printed as an image.

## Results for every paper

Each cell shows **found / clean** in percent. ✅ means the paper passed.

### New set (rules frozen)

| # | Paper | Publisher | Words | PaddleOCR-VL | Docling | Notes |
|---|---|---|---|---|---|---|
| 01 | Methods for segmenting cracks in 3d images of concrete: A comparison based on semi-synthetic images (2022) | Elsevier | 1192 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 |  |
| 02 | Integrated APC-GAN and AttuNet Framework for Automated Pavement Crack Pixel-Level Segmentation: A New Solution to Small Training Datasets (2023) | IEEE | 1479 | ✅ 100.0 / 99.1 | ✅ 99.9 / 99.9 | A page header was left in; too short to fail the paper. Fixed. |
| 03 | Accurate Classification of Tunnel Lining Cracks Using Lightweight ShuffleNetV2-1.0-SE Model with DCGAN-Based Data Augmentation and Transfer Learning (2024) | MDPI | 985 | ✅ 100.0 / 100.0 | ❌ 100.0 / 83.8 | Docling repeated about 85 words and added publisher details. |
| 04 | Pavement Crack Image Generation and Data Balancing Using Deep Adversarial Generative Networks (2024) | Other | 960 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 |  |
| 05 | Unsupervised PG-DDPM-augmented mixed dataset for training an accurate concrete bridge crack detection model under small samples (2025) | Elsevier | 1733 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 |  |
| 06 | Modeling cracks and fractures (2005) | Springer | 1226 | ✅ 100.0 / 100.0 | ❌ 99.8 / 90.4 | Docling added a second copy of the abstract. |
| 07 | Generating Surface Crack Patterns (2006) | ACM | 423 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 |  |
| 08 | Crack pattern formation in thin film lithium-ion battery electrodes (2011) | Other | 368 | ❌ 100.0 / 96.1 | ❌ 100.0 / 96.1 | No introduction heading. A submission notice was left at the start. Fixed. |
| 09 | Procedural models for cartoon cracks and fractures animations (2012) | Springer | 393 | ❌ 91.3 / 100.0 | ❌ 100.0 / 94.0 | A clean-up rule removed the last sentence, mistaking it for a caption. Fixed. |
| 10 | Adaptive tearing and cracking of thin sheets (2014) | ACM | 676 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 |  |
| 11 | A Method for 3D Rock Fracturing Simulation Based Havok (2015) | IEEE | 367 | ✅ 100.0 / 100.0 | ❌ 100.0 / 95.3 | Docling kept a funding note. |
| 12 | Design with Minimal Intervention: Drawing with Light and Cracks (2018) | ACM | 477 | ❌ 100.0 / 95.2 | ✅ 100.0 / 100.0 | A copyright notice was left in the middle. Fixed. |
| 13 | Stable and realistic crack pattern generation using a cracking node method (2018) | Springer | 1220 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 |  |
| 14 | Physics based graphics models in 3D synthetic environments as autonomous vision-based inspection testbeds (2022) | MDPI | 1150 | ✅ 100.0 / 100.0 | ❌ 100.0 / 73.1 | Docling repeated about 400 words. |
| 15 | Synthetic data augmentation for high-resolution X-ray welding defect detection and classification based on a small number of real samples (2024) | Elsevier | 1152 | ✅ 100.0 / 100.0 | ✅ 99.9 / 99.8 |  |
| 16 | Quantifying Topological Uncertainty in Fractured Systems using Graph Theory and Machine Learning (2018) | Springer | 974 | ✅ 100.0 / 100.0 | ✅ 100.0 / 99.5 | No introduction heading; the start was found correctly. |
| 17 | A graph-theoretic approach for multiscale modeling and prediction of crack propagation in polycrystalline materials (2021) | Elsevier | 1514 | ✅ 100.0 / 100.0 | ❌ 98.7 / 99.7 | PaddleOCR-VL garbled one formula. Docling left out a formula, which caused its lower score. |
| 18 | Geodesic Geometry on Graphs (2022) | Springer | 776 | ✅ 100.0 / 100.0 | ❌ 98.2 / 96.5 | Docling kept an editor and funding note. |
| 19 | Graph neural networks for simulating crack coalescence and propagation in brittle materials (2022) | Elsevier | 1123 | ✅ 100.0 / 100.0 | ✅ 99.3 / 99.5 | Docling wrote some formula symbols differently. |
| 20 | An efficient composite graph theory and machine learning method for estimating fracture (2025) | Elsevier | 1214 | ✅ 100.0 / 100.0 | ✅ 99.8 / 99.7 |  |

The reviewer marked all 20 PaddleOCR-VL texts as correct after the fixes.

### First set (after final fixes)

| # | Paper | Why chosen | PaddleOCR-VL | OvisOCR3 | Docling | GROBID | Notes |
|---|---|---|---|---|---|---|---|
| 01 | Deep leaf-bootstrapping generative adversarial network for structural image data augmentation (2019) | Wiley, two columns | ✅ 99.8 / 99.6 | ✅ 99.8 / 99.4 | ❌ 100.0 / 96.8 | ❌ 81.5 / 89.2 | Docling kept a download notice inside a paragraph. GROBID lost about 170 words and mixed in text from Figure 1. |
| 02 | CrackGAN: Pavement Crack Detection Using Partially Accurate Ground Truths Based on Generative Adversarial Learning (2020) | IEEE, two columns | ✅ 100.0 / 100.0 | ✅ 100.0 / 98.4 | ✅ 99.9 / 99.9 | ✅ 99.9 / 99.9 | No problems. |
| 03 | Pavement crack detection algorithm based on generative adversarial network and convolutional neural network under small samples (2022) | Elsevier | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ✅ 100.0 / 99.7 | ✅ 100.0 / 100.0 | No problems. |
| 04 | Synthetic data augmentation for pixel-wise steel fatigue crack identification using fully convolutional networks (2022) | ASCE | ✅ 99.9 / 99.9 | ✅ 100.0 / 99.0 | ✅ 100.0 / 99.9 | ❌ 100.0 / 97.9 | GROBID included the title and authors. |
| 05 | Image-to-Image Translation-Based Structural Damage Data Augmentation for Infrastructure Inspection Using Unmanned Aerial Vehicle (2023) | MDPI, one column | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ✅ 99.8 / 99.9 | ✅ 99.8 / 99.3 | No problems. |
| 06 | Improving Post-Earthquake Crack Detection using Semi-Synthetic Generated Images (2024) | arXiv, one column | ✅ 100.0 / 100.0 | ✅ 100.0 / 99.4 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | No problems. |
| 07 | Generation of synthetic dataset to improve deep learning models for pavement distress assessment (2025) | Springer, combined heading | ✅ 99.9 / 99.9 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ❌ 100.0 / 97.8 | GROBID included stray reference numbers. |
| 08 | Siamese Convolutional Neural Networks to Quantify Crack Pattern Similarity in Masonry Facades (2023) | Taylor & Francis, intro has subsections | ✅ 99.7 / 99.8 | ✅ 99.8 / 99.9 | ✅ 100.0 / 99.8 | ❌ 98.5 / 100.0 | GROBID dropped the subheadings. |
| 09 | Road Pavement Crack Detection Using Deep Learning with Synthetic Data (2019) | v1 text was very short | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ❌ nothing found | GROBID missed the heading. |
| 10 | Automatic Detection and Counting System for Pavement Cracks Based on PCGAN and YOLO-MF (2022) | v1 kept only 759 characters | ✅ 99.9 / 99.9 | ✅ 99.9 / 99.9 | ❌ 100.0 / 94.4 | ❌ nothing found | Docling kept author details. GROBID missed the heading. |
| 11 | Generative adversarial network for real-time identification and pixel-level annotation of highway pavement distresses (2025) | v1 found only 1 citation | ✅ 100.0 / 100.0 | ❌ 100.0 / 92.0 | ❌ 100.0 / 92.0 | ❌ 78.3 / 98.4 | Docling and OvisOCR3 kept a list of abbreviations. GROBID lost about 175 words. |
| 12 | Rendering cracks in Batik (2004) | v1 kept only 255 characters | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ❌ 18.1 / 100.0 | GROBID kept only the first sentences. |
| 13 | Computer-Generated Batik Crack in Real Time (2014) | v1 found no citations | ✅ 100.0 / 100.0 | ✅ 100.0 / 98.7 | ✅ 100.0 / 100.0 | ❌ 100.0 / 48.6 | Both VLMs placed the heading after the introduction; a rule now corrects this. GROBID mixed in other text. |
| 14 | A data-driven hybrid approach to generate synthetic data for unavailable damage scenarios in welded rails for ultrasonic guided wave monitoring (2023) | very long introduction | ✅ 100.0 / 99.9 | ✅ 99.9 / 99.1 | ✅ 100.0 / 99.1 | ✅ 100.0 / 99.8 | No problems. |
| 15 | Probabilistic analysis and simulation of crack propagation in concrete pavements and surfaces (2022) | no Introduction heading | ✅ 100.0 / 100.0 | ✅ 99.7 / 99.3 | ✅ 99.9 / 99.8 | ❌ nothing found | No introduction heading. GROBID found nothing. |
| 16 | Extracting insights from the shape of complex data using topology (2013) | no Introduction heading | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ✅ 99.8 / 99.6 | ❌ nothing found | No introduction heading. GROBID found nothing. |
| 17 | Using Wasserstein Distance and Conditionality for Stable and Selective Data Augmentation in Pavement Crack Analysis (2024) | thesis, chapter 1 | ✅ 99.7 / 99.6 | ❌ 99.7 / 91.2 | ✅ 99.7 / 99.9 | ❌ nothing found | PaddleOCR-VL invented one phrase (see below). OvisOCR3 ran on into chapter 2. GROBID found nothing. |
| 18 | Primitive-based Crack Synthesis with Guidance Vector Field (2019) | thesis | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ❌ nothing found | GROBID found nothing. |
| 19 | A behavioral model of cracks and its applications to CG (1991) | scanned | ✅ 100.0 / 100.0 | ✅ 100.0 / 100.0 | ❌ 92.5 / 95.0 | ❌ nothing found | Docling joined words together and moved a sentence. GROBID failed on the scan. |
| 20 | A transformation for extracting new descriptors of shape (1967) | scan, poor quality | ✅ 99.8 / 99.8 | ✅ 99.9 / 99.9 | ❌ 98.4 / 98.4 | ❌ nothing found | Docling moved a sentence. GROBID failed on the scan. Both VLMs corrected a printed typo ("unkown"). |

### Checking notes for the first set

The reviewer started from a plain text draft copied from each PDF, not from the output of any of the four tools. These notes show what a simple text copy gets wrong, and why the clean-up step is needed.

| # | Paper | Unwanted text or errors in the draft |
|---|---|---|
| 01 | Deep leaf-bootstrapping generative adversarial network for structural image data augmentation | Figure 1 with its contents and caption |
| 02 | CrackGAN: Pavement Crack Detection Using Partially Accurate Ground Truths Based on Generative Adversarial Learning | Author details, footnotes |
| 03 | Pavement crack detection algorithm based on generative adversarial network and convolutional neural network under small samples | Caption of Figure 1 |
| 04 | Synthetic data augmentation for pixel-wise steel fatigue crack identification using fully convolutional networks | Title, abstract, footer, author details |
| 05 | Image-to-Image Translation-Based Structural Damage Data Augmentation for Infrastructure Inspection Using Unmanned Aerial Vehicle | Footer notes |
| 06 | Improving Post-Earthquake Crack Detection using Semi-Synthetic Generated Images | Nothing; looked good |
| 07 | Generation of synthetic dataset to improve deep learning models for pavement distress assessment | Research objectives section, footnotes, author details |
| 08 | Siamese Convolutional Neural Networks to Quantify Crack Pattern Similarity in Masonry Facades | Footnotes, author details |
| 09 | Road Pavement Crack Detection Using Deep Learning with Synthetic Data | Nothing; looked good |
| 10 | Automatic Detection and Counting System for Pavement Cracks Based on PCGAN and YOLO-MF | Footnotes, and Table 1 in the middle of the text |
| 11 | Generative adversarial network for real-time identification and pixel-level annotation of highway pavement distresses | Footnotes, figure captions |
| 12 | Rendering cracks in Batik | Email addresses |
| 13 | Computer-Generated Batik Crack in Real Time | Figure 2 text and caption, page headers |
| 14 | A data-driven hybrid approach to generate synthetic data for unavailable damage scenarios in welded rails for ultrasonic guided wave monitoring | Nothing; looked good |
| 15 | Probabilistic analysis and simulation of crack propagation in concrete pavements and surfaces | Two later sections (literature and research objectives) |
| 16 | Extracting insights from the shape of complex data using topology | Author details |
| 17 | Using Wasserstein Distance and Conditionality for Stable and Selective Data Augmentation in Pavement Crack Analysis | Page headers |
| 18 | Primitive-based Crack Synthesis with Guidance Vector Field | Caption of Figure 1 |
| 19 | A behavioral model of cracks and its applications to CG | Footnotes, figure captions |
| 20 | A transformation for extracting new descriptors of shape | First two paragraphs were gibberish and were corrected by hand |

## Limits of this test

- 40 papers is a small sample, and most are about cracks, pavements and graph theory.
- One person checked the papers. The new set was checked less closely than the first.
- Formulas and symbols count as words, so a different way of writing a formula lowers the score even when the sentence is right.
- Raised citation numbers, as in "block¹", are not scored separately. Papers that use only these have no citation score.
- Scores measure the introduction text only. Reference lists were not tested.

## Data

- [`results/first20.csv`](results/first20.csv): every score for the first set, at all three stages.
- [`results/new20.csv`](results/new20.csv): every score for the new set.

The papers and extracted texts are not included, because they are under copyright.
