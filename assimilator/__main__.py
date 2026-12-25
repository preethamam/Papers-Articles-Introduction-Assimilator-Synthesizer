"""Command line: python -m assimilator extract "<folder of PDFs>" --project "<file>.sqlite" """
import argparse
import csv
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

from .engine import extract_folder
from .readers import MODES, ReaderUnavailable
from .settings import Settings
from .store import Project


def export(project, folder):
    """Write each introduction to a text file, and the list of papers to papers.csv."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "papers.csv", "w", newline="", encoding="utf-8-sig") as file:
        table = csv.writer(file)
        table.writerow(["id", "file", "state", "reader", "words", "pages", "seconds", "to check"])
        for paper in project.papers():
            words = len(paper["introduction"].split())
            notes = " ".join(flag["message"] for flag in paper["flags"])
            table.writerow([paper["id"], paper["file"], paper["state"], paper["reader"], words, paper["pages"], paper["seconds"], notes])
            (folder / f"{paper['id']:03d}.txt").write_text(paper["introduction"], encoding="utf-8")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="assimilator")
    commands = parser.add_subparsers(dest="command", required=True)
    extract = commands.add_parser("extract", help="extract the introductions of a folder of PDFs")
    extract.add_argument("folder", type=Path)
    extract.add_argument("--project", type=Path, required=True, help="project file to create or continue")
    extract.add_argument("--mode", choices=MODES, default="auto")
    extract.add_argument("--gpus", help='one GPU number per worker, such as "0,1" or "0,0", or "none"; default: as many as fit')
    extract.add_argument("--cpu", type=int, metavar="PERCENT", help="share of the processor threads to use, 1 to 100; default: 80")
    extract.add_argument("--again", action="store_true", help="also repeat papers that are already done")
    extract.add_argument("--export", type=Path, help="also write the introductions to this folder")
    options = parser.parse_args()
    if not options.folder.is_dir():
        parser.error(f"Folder not found: {options.folder}")
    if options.cpu is not None and not 1 <= options.cpu <= 100:
        parser.error("--cpu must be between 1 and 100")
    settings = Settings.load()
    if options.cpu:
        settings = replace(settings, cpu_percent=options.cpu)
    gpus = None if options.gpus is None else [] if options.gpus == "none" else [int(n) for n in options.gpus.split(",")]

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: (print("Stopping after the current papers..."), stop.set()))

    def show(result, done, total):
        notes = "; ".join(flag.message for flag in result.flags)
        print(f"[{done}/{total}] {result.state:<6} {result.seconds:6.1f} s  {result.file[:70]}  {notes}", flush=True)

    started = time.monotonic()
    options.project.parent.mkdir(parents=True, exist_ok=True)
    with Project(options.project) as project, open(options.project.with_suffix(".log"), "a", encoding="utf-8") as log:
        try:
            results = extract_folder(options.folder, project, options.mode, settings=settings, gpus=gpus, again=options.again, log=log, on_result=show, stop=stop)
        except ReaderUnavailable as error:
            sys.exit(str(error))
        if options.export:
            export(project, options.export)
    count = {state: sum(result.state == state for result in results) for state in ("ok", "review", "failed")}
    print(f"{len(results)} papers in {time.monotonic() - started:.0f} s: {count['ok']} ok, {count['review']} to review, {count['failed']} failed")


if __name__ == "__main__":
    main()
