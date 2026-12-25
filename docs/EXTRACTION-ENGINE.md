# Extraction engine

The engine reads a folder of PDFs, extracts each introduction, and marks the ones that need checking. It has no graphical interface yet, so for now it runs from a terminal. Accuracy figures are in [EXTRACTION-RESULTS.md](EXTRACTION-RESULTS.md).

## Set up

1. Install Python 3.11 or later, then run this in the project folder:

   ```
   pip install -e ".[docling]"
   ```

   This is enough for the **Faster** mode.

2. For **PaddleOCR-VL**, which is more accurate and reads scans better, you also need:
   - a separate Python environment with [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) and `pypdfium2`
   - [llama.cpp](https://github.com/ggml-org/llama.cpp/releases)
   - the two PaddleOCR-VL-1.8 GGUF model files

   Then enter their locations in `settings.json`:

   ```json
   {
     "paddle_python": "path to the Python program in that environment",
     "llama_server_gpu": "path to llama-server, GPU version",
     "llama_server_cpu": "path to llama-server, CPU version",
     "paddle_model": "path to the model (.gguf)",
     "paddle_mmproj": "path to the mmproj file (.gguf)"
   }
   ```

| System | Location of `settings.json` |
|---|---|
| Windows | `%APPDATA%\assimilator\` |
| macOS | `~/Library/Application Support/assimilator/` |
| Linux | `~/.config/assimilator/` |

The v2.0 installer is meant to replace these steps.

## Run

```
python -m assimilator extract "folder of PDFs" --project "my project.sqlite" --export "results"
```

| Option | Meaning |
|---|---|
| `--mode auto` | Default. PaddleOCR-VL if there is an NVIDIA GPU, otherwise Docling. Scans always use PaddleOCR-VL if it is set up. |
| `--mode best` | PaddleOCR-VL for every paper |
| `--mode faster` | Docling, with PaddleOCR-VL only for scans |
| `--export` | Also write each introduction to a text file, with a list in `papers.csv` |
| `--again` | Repeat papers that are already done |
| `--gpus` | One GPU number per worker, such as `0,1`, or `none`. Default: every NVIDIA GPU with enough free memory |
| `--cpu` | Share of the processor threads to use, in percent. Default: 80 |

You can stop with Ctrl+C and run the same command later. Finished papers are kept and skipped.

## Speed

The engine reads several papers at the same time and adapts to the computer:

- **With NVIDIA GPUs:** it uses all of them, with up to two workers on each GPU, depending on its free memory.
- **Without a GPU:** it shares 80% of the processor threads between several Docling workers. PaddleOCR-VL reads one paper at a time with all of those threads.
- **Memory:** it starts fewer workers if the computer has little free memory.

To always use a different share of the processor, add `"cpu_percent": 100` to `settings.json`.

Measured on a computer with four RTX A4500 GPUs and a 16-core processor (32 threads):

| Papers | Reader | Hardware | Time |
|---|---|---|---|
| 66 | PaddleOCR-VL | four GPUs | 160 s |
| 66 | PaddleOCR-VL | one GPU | 643 s |
| 66 | Docling | four GPUs | 63 s |
| 24 | Docling | processor only | 151 s |

More workers than this gave little or no extra speed in our tests, but used much more memory.

## Results

Each paper is marked **ok**, **review** or **failed**. A paper is marked for review when:

- it contains words that are not in the PDF's own text
- a passage appears twice
- publisher or author details may be mixed in
- the start or end of the introduction is uncertain
- it is unusually short or long, or has no recognised citations
- it is a scan, because its words can't be checked against the PDF

"ok" means that no check found a problem. It does not guarantee that the text is perfect. In particular, the checks can't yet tell whether a sentence is missing.

## Tests

```
pip install -e ".[dev]"
python -m pytest
```

The tests need no GPU, models or real papers.
