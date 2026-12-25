import io
import json
import threading
from types import SimpleNamespace

import pytest

from assimilator.engine import extract_folder, prepare_all
from assimilator.extraction import pdf
from assimilator.readers import DOCLING, PADDLE, Place, ReaderUnavailable, choose_reader, devices
from assimilator.readers.worker import serve
from assimilator.settings import Settings, free_gpus
from assimilator.store import Project

from fake import BODY, FakeClient, make_pdf, paper_markdown


@pytest.fixture
def project(tmp_path):
    with Project(tmp_path / "test.sqlite") as project:
        yield project


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "papers").mkdir()
    return tmp_path / "papers"


def run(folder, project, answers, calls=None, **options):
    make = lambda *_: FakeClient(answers, calls)
    return {r.file: r for r in extract_folder(folder, project, settings=Settings(), gpus=[], make_client=make, **options)}


def test_modes():
    pick = lambda mode, scanned=False, ready=True, gpu=True: choose_reader(mode, scanned, ready, gpu)
    assert pick("auto") is PADDLE
    assert pick("auto", gpu=False) is DOCLING
    assert pick("auto", ready=False) is DOCLING
    assert pick("auto", scanned=True, gpu=False) is PADDLE
    assert pick("faster") is DOCLING
    assert pick("faster", scanned=True) is PADDLE
    assert pick("faster", scanned=True, ready=False) is DOCLING
    assert pick("best", gpu=False) is PADDLE
    with pytest.raises(ReaderUnavailable):
        pick("best", ready=False)


def test_number_of_workers(monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: 32)
    threads = Settings().threads()
    assert threads == 25  # 80%
    assert Settings(cpu_percent=100).threads() == 32
    plenty = 400_000
    gpus = [0, 1, 2, 3, 0, 1, 2, 3]
    assert devices(PADDLE, gpus, 66, threads, plenty) == [Place(gpu, 3) for gpu in gpus]
    assert devices(PADDLE, gpus, 4, threads, plenty) == [Place(gpu, 6) for gpu in (0, 1, 2, 3)]
    assert devices(PADDLE, [], 66, threads, plenty) == [Place(None, 25)]
    assert devices(DOCLING, [], 66, threads, plenty) == [Place(None, 6)] * 4


def test_small_computers_get_fewer_workers():
    assert devices(DOCLING, [], 66, 25, 11_000) == [Place(None, 12)] * 2
    assert devices(DOCLING, [], 66, 3, 1_000) == [Place(None, 3)]
    assert devices(PADDLE, [0, 0], 66, 1, 1_000) == [Place(0, 1)]


def test_many_papers_are_opened_in_several_processes(folder):
    paths = [make_pdf(folder / f"{n:02d}.pdf", [BODY]) for n in range(16)]
    options = {"mode": "faster", "paddle_ready": False, "has_gpu": False}
    results = prepare_all(paths, 2, **options)
    assert [(result.file, reader) for result, reader in results] == [(path.name, DOCLING) for path in paths]
    assert results == prepare_all(paths, 1, **options)


def test_a_gpu_with_enough_memory_gets_two_workers(monkeypatch):
    output = "0, 20000\n1, 7000\n2, 900\n"
    monkeypatch.setattr("shutil.which", lambda _: "nvidia-smi")
    monkeypatch.setattr("subprocess.run", lambda *_, **__: SimpleNamespace(stdout=output))
    assert free_gpus() == [0, 1, 0]


def test_scan_detection(tmp_path):
    text = make_pdf(tmp_path / "text.pdf", [BODY, BODY])
    blank = make_pdf(tmp_path / "blank.pdf", ["", ""])
    assert pdf.inspect(text) == pdf.PdfInfo(2, False)
    assert pdf.inspect(blank).scanned


def test_folder_with_every_outcome(folder, project):
    make_pdf(folder / "good.pdf", [BODY])
    make_pdf(folder / "invented.PDF", [BODY])
    make_pdf(folder / "nothing.pdf", [BODY])
    make_pdf(folder / "error.pdf", [BODY])
    (folder / "damaged.pdf").write_bytes(b"not a pdf")
    (folder / "notes.txt").write_text("ignored")
    answers = {
        "good.pdf": paper_markdown(),
        "invented.PDF": paper_markdown(BODY + " These words were never printed anywhere in it."),
        "nothing.pdf": "# Only a title",
        "error.pdf": "error",
    }
    progress = []
    results = run(folder, project, answers, on_result=lambda result, done, total: progress.append((done, total)))
    assert {file: (r.state, [f.code for f in r.flags]) for file, r in results.items()} == {
        "good.pdf": ("ok", []),
        "invented.PDF": ("review", ["not_in_pdf"]),
        "nothing.pdf": ("failed", ["not_found"]),
        "error.pdf": ("failed", ["reader_error"]),
        "damaged.pdf": ("failed", ["unreadable"]),
    }
    assert progress == [(n, 5) for n in range(1, 6)]
    assert results["good.pdf"].introduction == BODY
    assert len(project.papers()) == 5


def test_only_new_changed_and_failed_papers_are_repeated(folder, project):
    make_pdf(folder / "a.pdf", [BODY])
    make_pdf(folder / "b.pdf", [BODY])
    assert run(folder, project, {"a.pdf": paper_markdown(), "b.pdf": "error"})["b.pdf"].state == "failed"
    ids = {p["file"]: p["id"] for p in project.papers()}
    answers = {"a.pdf": paper_markdown(), "b.pdf": paper_markdown(), "c.pdf": paper_markdown()}
    make_pdf(folder / "c.pdf", [BODY])
    assert set(run(folder, project, answers)) == {"b.pdf", "c.pdf"}
    assert run(folder, project, answers) == {}
    make_pdf(folder / "a.pdf", [BODY, "changed"])
    assert set(run(folder, project, answers)) == {"a.pdf"}
    assert len(run(folder, project, answers, again=True)) == 3
    assert {p["file"]: p["id"] for p in project.papers()}.items() >= ids.items()  # IDs never change


def test_a_crashed_reader_is_restarted(folder, project):
    make_pdf(folder / "a.pdf", [BODY])
    calls = []
    results = run(folder, project, {"a.pdf": ["crash", paper_markdown()]}, calls)
    assert results["a.pdf"].state == "ok"
    assert calls.count("killed") == 1 and calls[-1] == "closed"


def test_reading_stops_when_the_introduction_ends(folder, project):
    make_pdf(folder / "a.pdf", [BODY] * 20)
    calls = []
    run(folder, project, {"a.pdf": [f"## 1 Introduction\n\n{BODY}", paper_markdown()]}, calls)
    assert [call for call in calls if call != "closed"] == [("a.pdf", 1, 8), ("a.pdf", 1, 20)]


def test_stop(folder, project):
    for name in "abc":
        make_pdf(folder / f"{name}.pdf", [BODY])
    stop = threading.Event()
    stop.set()
    assert run(folder, project, {}, stop=stop) == {}


def test_a_bug_is_not_hidden(folder, project):
    make_pdf(folder / "a.pdf", [BODY])
    with pytest.raises(KeyError):
        run(folder, project, {})


def test_project_can_be_reopened(folder, tmp_path):
    make_pdf(folder / "a.pdf", [BODY])
    with Project(tmp_path / "p.sqlite") as project:
        run(folder, project, {"a.pdf": paper_markdown()})
    with Project(tmp_path / "p.sqlite") as project:
        assert project.papers()[0]["introduction"] == BODY


def test_worker_messages():
    class Reader:
        def read(self, pdf, first, last):
            if pdf == "bad":
                raise ValueError("no")
            return f"{pdf} {first}-{last}"

        def close(self):
            answers.append("closed")

    answers = []
    requests = io.StringIO("".join(json.dumps({"pdf": name, "first": 1, "last": 4}) + "\n" for name in ("bad", "good")))
    serve(Reader, requests, answers.append)
    assert answers == [{"ready": True}, {"error": "ValueError: no"}, {"markdown": "good 1-4"}, "closed"]

    def broken():
        raise ImportError("missing")

    answers.clear()
    serve(broken, io.StringIO(""), answers.append)
    assert answers == [{"error": "ImportError: missing"}]
