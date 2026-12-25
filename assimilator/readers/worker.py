"""Runs one reader in its own process, because the readers need different Python environments.

Reads one JSON request per line, {"pdf": ..., "first": 1, "last": 4}, and answers {"markdown": ...}
or {"error": ...}. Imports only what the chosen reader needs.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PADDLE_ALIAS = "PaddleOCR-VL-1.8-0.9B"


class DoclingReader:
    def __init__(self, options):
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        pipeline = PdfPipelineOptions()
        pipeline.do_ocr = True
        pipeline.do_table_structure = False
        device = "cpu" if options.gpu is None else "cuda"  # the parent process makes only one GPU visible
        pipeline.accelerator_options = AcceleratorOptions(num_threads=options.threads, device=device)
        self.converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline)})
        self.converter.initialize_pipeline(InputFormat.PDF)

    def read(self, pdf, first, last):
        return self.converter.convert(pdf, page_range=(first, last)).document.export_to_markdown()

    def close(self):
        pass


class PaddleReader:
    """PaddleOCR finds the layout; the words are read by a llama.cpp server that belongs to this process."""

    def __init__(self, options):
        self.server = None
        self.folder = tempfile.TemporaryDirectory(prefix="assimilator-")
        try:
            url = self._start_server(options)
            from paddleocr import PaddleOCRVL

            self.pipeline = PaddleOCRVL(
                pipeline_version="v1.8",
                device="cpu" if options.gpu is None else "gpu:0",
                vl_rec_backend="llama-cpp-server",
                vl_rec_server_url=url + "/v1",
                vl_rec_api_model_name=PADDLE_ALIAS,
                vl_rec_max_concurrency=8 if options.gpu is not None else 2,
            )
            self._wait_for_server(url)
        except BaseException:
            self.close()
            raise

    def _start_server(self, options):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        size = ["-ngl", "0", "--parallel", "2", "-c", "24576", "-t", str(options.threads)]
        if options.gpu is not None:
            size = ["-ngl", "99", "--parallel", "8", "-c", "98304"]
        command = [options.server, "-m", options.model, "--mmproj", options.mmproj, "--alias", PADDLE_ALIAS, *size]
        command += ["--host", "127.0.0.1", "--port", str(port), "--jinja"]
        self.server = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr)
        return f"http://127.0.0.1:{port}"

    def _wait_for_server(self, url, seconds=180):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.server.poll() is not None:
                raise RuntimeError("The PaddleOCR-VL server stopped while starting.")
            try:
                with urllib.request.urlopen(url + "/health", timeout=5) as answer:
                    if answer.status == 200:
                        return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("The PaddleOCR-VL server did not start in time.")

    def read(self, pdf, first, last):
        import pypdfium2 as pdfium

        images = []
        with pdfium.PdfDocument(pdf) as doc:
            for page in range(first - 1, min(last, len(doc))):
                image = Path(self.folder.name) / f"{page:04d}.png"
                doc[page].render(scale=150 / 72).to_pil().convert("RGB").save(image)
                images.append(str(image))
        return "\n\n".join(result.markdown["markdown_texts"] for result in self.pipeline.predict(images))

    def close(self):
        if self.server and self.server.poll() is None:
            self.server.kill()
            self.server.wait(10)
        self.folder.cleanup()


READERS = {"docling": DoclingReader, "paddle": PaddleReader}


def serve(make_reader, requests, answer):
    """Answer requests until the input closes, which also happens if the parent process dies."""
    try:
        reader = make_reader()
    except Exception as error:
        answer({"error": f"{type(error).__name__}: {error}"})
        return
    try:
        answer({"ready": True})
        for line in requests:
            request = json.loads(line)
            try:
                answer({"markdown": reader.read(request["pdf"], request["first"], request["last"])})
            except Exception as error:
                answer({"error": f"{type(error).__name__}: {error}"})
    finally:
        reader.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("reader", choices=READERS)
    parser.add_argument("--gpu", type=int)
    parser.add_argument("--threads", type=int, default=4)
    for name in ("--server", "--model", "--mmproj"):
        parser.add_argument(name, default="")
    options = parser.parse_args()

    # The libraries print to standard output, so keep the real one for answers and send the rest to the log.
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    def answer(message):
        channel.write(json.dumps(message) + "\n")
        channel.flush()

    serve(lambda: READERS[options.reader](options), sys.stdin, answer)


if __name__ == "__main__":
    main()
