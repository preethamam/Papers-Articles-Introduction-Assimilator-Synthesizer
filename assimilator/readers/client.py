"""Talks to a reader process, and stops it if it hangs."""
import json
import os
import queue
import signal
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START_SECONDS = 900  # the first start may download models
READ_SECONDS = 900


class ReaderError(Exception):
    """The reader could not read these pages."""


class ReaderStopped(ReaderError):
    """The reader process crashed, hung or did not start."""


class ReaderClient:
    def __init__(self, reader, settings, place, log):
        gpu = place.gpu
        command = [settings.paddle_python if reader.name == "paddle" else settings.docling_python]
        command += ["-m", "assimilator.readers.worker", reader.name, "--threads", str(place.threads)]
        environment = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "OMP_NUM_THREADS": str(place.threads)}
        if gpu is not None:
            command += ["--gpu", str(gpu)]
            environment["CUDA_VISIBLE_DEVICES"] = str(gpu)
            environment["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"  # the same numbering as nvidia-smi
        if reader.name == "paddle":
            command += ["--server", settings.server(gpu is not None)]
            command += ["--model", settings.paddle_model, "--mmproj", settings.paddle_mmproj]
        self._start(command, environment, log)

    def _start(self, command, environment, log):
        group = {} if sys.platform == "win32" else {"start_new_session": True}
        hidden = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            env=environment, text=True, encoding="utf-8", **group, **hidden,
        )
        self.answers = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()
        try:
            self._answer(START_SECONDS)
        except ReaderError as error:
            self.kill()
            raise ReaderStopped(f"The reader did not start. {error}") from error

    def _listen(self):
        for line in self.process.stdout:
            self.answers.put(line)
        self.answers.put(None)

    def _answer(self, seconds):
        try:
            line = self.answers.get(timeout=seconds)
        except queue.Empty:
            self.kill()
            raise ReaderStopped(f"The reader gave no answer for {seconds} seconds.") from None
        if line is None:
            raise ReaderStopped("The reader stopped unexpectedly.")
        message = json.loads(line)
        if "error" in message:
            raise ReaderError(message["error"])
        return message

    def read(self, pdf, first, last):
        """Markdown of pages first to last, counted from 1."""
        try:
            self.process.stdin.write(json.dumps({"pdf": str(pdf), "first": first, "last": last}) + "\n")
            self.process.stdin.flush()
        except OSError as error:
            raise ReaderStopped("The reader stopped unexpectedly.") from error
        return self._answer(READ_SECONDS)["markdown"]

    def close(self):
        """Let the process finish by itself, then make sure that it has."""
        try:
            self.process.stdin.close()
            self.process.wait(20)
        except (OSError, subprocess.TimeoutExpired):
            self.kill()

    def kill(self):
        """Stop the process and everything it started, such as the PaddleOCR-VL server."""
        if self.process.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.process.pid)], capture_output=True)
        else:
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait(20)
