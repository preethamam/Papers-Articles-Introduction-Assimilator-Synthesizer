"""Readers turn PDF pages into Markdown. To add one, describe it here and add its class to worker.py."""
from dataclasses import dataclass

MODES = {"auto": "Automatic", "best": "Best accuracy", "faster": "Faster"}


@dataclass(frozen=True)
class Reader:
    name: str
    title: str
    steps: tuple  # page ranges to read, one after another, until the introduction ends
    adds_up: bool  # True: each step gives new pages. False: each step starts again from page 1.


PADDLE = Reader("paddle", "PaddleOCR-VL", tuple((a, a + 3) for a in range(1, 29, 4)), True)
DOCLING = Reader("docling", "Docling", ((1, 8), (1, 26)), False)


class ReaderUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Place:
    """Where one worker runs."""

    gpu: int | None  # None: the processor
    threads: int


def choose_reader(mode, scanned, paddle_ready, has_gpu):
    """Which reader to use for one paper."""
    if mode not in MODES:
        raise ValueError(f"Unknown mode: {mode}")
    if mode == "best":
        if not paddle_ready:
            raise ReaderUnavailable("Best accuracy needs PaddleOCR-VL, which is not set up on this computer.")
        return PADDLE
    if paddle_ready and (scanned or (mode == "auto" and has_gpu)):
        return PADDLE
    return DOCLING


WORKER_THREADS = 6  # on the processor, more threads per worker, or more workers with fewer threads, were not faster
GPU_WORKER_THREADS = 3
WORKER_RAM_MB = 5000


def devices(reader, gpus, papers, threads, memory_mb):
    """One place per worker, sharing out the processor threads. gpus has one GPU number per worker that fits there."""
    fits = min(papers, memory_mb // WORKER_RAM_MB)
    if gpus:
        gpus = gpus[:max(1, min(fits, threads // GPU_WORKER_THREADS))]
        return [Place(gpu, max(1, threads // len(gpus))) for gpu in gpus]
    if reader is PADDLE:  # its server already reads several parts of a page at once
        return [Place(None, threads)]
    workers = max(1, min(fits, threads // WORKER_THREADS))
    return [Place(None, threads // workers)] * workers
