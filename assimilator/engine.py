"""Extract the introductions of a folder of papers. Used by the command line now and by the GUI later."""
import hashlib
import queue
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from .extraction import pdf
from .extraction.checks import Flag, find_flags
from .extraction.cleanup import clean
from .extraction.slicer import slice_introduction
from .readers import choose_reader, devices
from .readers.client import ReaderClient, ReaderError, ReaderStopped
from .settings import Settings, free_gpus, free_memory_mb

FOUND = ("ok", "unsure_end", "recovered")
NO_HEADING_PAGES = 12  # stop looking here, except in long documents such as theses
LONG_DOCUMENT = 40
TRIES = 2
PAPERS_PER_PROCESS = 8  # when opening the files; starting a process for fewer is not worth it


@dataclass
class Result:
    file: str
    sha256: str = ""
    mode: str = ""
    reader: str = ""
    state: str = "failed"  # ok, review or failed
    introduction: str = ""
    flags: list = field(default_factory=list)
    removed: list = field(default_factory=list)
    markdown: str = ""
    pages: int = 0
    pages_read: int = 0
    scanned: bool = False
    seconds: float = 0.0


def find_papers(folder):
    return sorted((path for path in Path(folder).iterdir() if path.suffix.lower() == ".pdf" and path.is_file()), key=lambda path: path.name.lower())


def read_until_end(client, reader, path, pages):
    """Read a few pages at a time and stop once the introduction ends. Return (markdown, text, status, pages read)."""
    markdown = text = ""
    status, last = "no_heading", 0
    for first, last in reader.steps:
        last = min(last, pages)
        part = client.read(path, first, last)
        markdown = f"{markdown}\n\n{part}" if reader.adds_up and markdown else part
        text, status = slice_introduction(markdown)
        if status in FOUND or last >= pages:
            break
        if status != "no_end" and last >= NO_HEADING_PAGES and pages < LONG_DOCUMENT:
            break
    return markdown, text, status, last


def extract_one(client, reader, path, result):
    """Fill in the result for one paper."""
    result.markdown, text, status, result.pages_read = read_until_end(client, reader, path, result.pages)
    result.introduction, result.removed = clean(text, result.markdown)
    source = "" if result.scanned else pdf.stored_text(path, result.pages_read)
    result.flags = find_flags(result.introduction, status, result.scanned, source)
    if not result.introduction:
        result.state = "failed"
    else:
        result.state = "review" if result.flags else "ok"


def prepare(path, mode, paddle_ready, has_gpu):
    """Return (result, reader). The reader is None if the file can't be opened."""
    result = Result(file=path.name, mode=mode)
    try:
        result.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        info = pdf.inspect(path)
    except Exception as error:  # damaged, locked by a password, or not downloaded from the cloud
        result.flags = [Flag("unreadable", f"The file could not be opened: {error}")]
        return result, None
    result.pages, result.scanned = info.pages, info.scanned
    reader = choose_reader(mode, info.scanned, paddle_ready, has_gpu)
    result.reader = reader.name
    return result, reader


def prepare_all(paths, threads, **options):
    """Prepare every paper, in several processes if there are many, because PDFium can't be used by several threads."""
    task = partial(prepare, **options)
    processes = min(threads, len(paths) // PAPERS_PER_PROCESS)
    if processes < 2:
        return list(map(task, paths))
    with ProcessPoolExecutor(processes) as pool:
        return list(pool.map(task, paths))


def extract_folder(folder, project, mode="auto", *, settings=None, gpus=None, again=False, log=None,
                   on_result=None, stop=None, make_client=ReaderClient):
    """Extract every paper in the folder and save each result as soon as it is ready.

    Papers already done in the same mode are skipped, unless they failed, their file changed or again is True.
    on_result(result, done, total) reports progress. Setting the stop event ends the run after the current papers.
    Returns the new results.
    """
    settings = settings or Settings.load()
    gpus = free_gpus() if gpus is None else gpus
    stop = stop or threading.Event()
    paddle_ready = settings.has_paddle(bool(gpus))
    known = {row["file"]: row for row in project.papers()}

    results, jobs = [], {}
    paths = find_papers(folder)
    prepared = prepare_all(paths, settings.threads(), mode=mode, paddle_ready=paddle_ready, has_gpu=bool(gpus))
    for path, (result, reader) in zip(paths, prepared):
        old = known.get(path.name)
        if old and not again and old["state"] != "failed" and (old["sha256"], old["mode"]) == (result.sha256, mode):
            continue
        if reader is None:
            results.append(result)
        else:
            jobs.setdefault(reader, []).append((path, result))
    total = len(results) + sum(map(len, jobs.values()))

    lock = threading.Lock()
    finished = []

    def finish(result):
        project.save(result)
        with lock:
            finished.append(result)
            done = len(finished)
            if on_result:
                on_result(result, done, total)

    for result in results:
        finish(result)
    for reader, papers in jobs.items():  # one reader at a time, so that they don't compete for memory
        places = devices(reader, gpus, len(papers), settings.threads(), free_memory_mb())
        _run_workers(reader, papers, places, settings, log, stop, finish, make_client)
    return finished


def _run_workers(reader, papers, places, settings, log, stop, finish, make_client):
    waiting = queue.SimpleQueue()
    for job in sorted(papers, key=lambda job: -min(job[1].pages, 28)):  # long papers first, so that no worker ends late
        waiting.put(job)
    problems = []

    def work(place):
        client = None
        try:
            while not stop.is_set():
                try:
                    path, result = waiting.get_nowait()
                except queue.Empty:
                    return
                started = time.monotonic()
                for attempt in range(TRIES):
                    try:
                        client = client or make_client(reader, settings, place, log)
                        extract_one(client, reader, path, result)
                        break
                    except ReaderError as error:
                        result.flags = [Flag("reader_error", f"{reader.title} could not read this paper: {error}")]
                        if isinstance(error, ReaderStopped):
                            if client:
                                client.kill()
                            client = None
                result.seconds = round(time.monotonic() - started, 1)
                finish(result)
        except Exception as error:  # a bug here must not look like a finished run
            problems.append(error)
            stop.set()
        finally:
            if client:
                client.close()

    threads = [threading.Thread(target=work, args=(place,)) for place in places]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if problems:
        raise problems[0]
