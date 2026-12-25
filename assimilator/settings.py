"""Where the reading tools are on this computer. Kept outside the project, so that no private path reaches Git."""
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, fields
from pathlib import Path

import psutil


def settings_file():
    if custom := os.environ.get("ASSIMILATOR_SETTINGS"):
        return Path(custom)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "assimilator" / "settings.json"


@dataclass(frozen=True)
class Settings:
    docling_python: str = sys.executable  # Python that has Docling installed
    paddle_python: str = ""  # Python that has PaddleOCR installed
    llama_server_gpu: str = ""  # llama.cpp server programs
    llama_server_cpu: str = ""
    paddle_model: str = ""  # PaddleOCR-VL GGUF files
    paddle_mmproj: str = ""
    cpu_percent: int = 80  # share of the processor threads to use

    @classmethod
    def load(cls):
        path = settings_file()
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        known = {field.name for field in fields(cls)}
        return cls(**{key: value for key, value in saved.items() if key in known and value})

    def threads(self):
        """How many processor threads the program may use."""
        return max(1, (os.cpu_count() or 4) * min(100, self.cpu_percent) // 100)

    def server(self, gpu):
        return self.llama_server_gpu if gpu else (self.llama_server_cpu or self.llama_server_gpu)

    def has_paddle(self, gpu):
        needed = (self.paddle_python, self.paddle_model, self.paddle_mmproj, self.server(gpu))
        return all(path and Path(path).is_file() for path in needed)


WORKER_MB = 6000  # GPU memory for one worker; PaddleOCR-VL uses about 5,400 MB


def free_memory_mb():
    return psutil.virtual_memory().available // 2**20


def free_gpus():
    """One entry per worker that fits: the number of an NVIDIA GPU. A GPU with room for two workers is listed twice."""
    program = shutil.which("nvidia-smi")
    if not program:
        return []
    query = [program, "--query-gpu=index,memory.free", "--format=csv,noheader,nounits"]
    try:
        output = subprocess.run(query, capture_output=True, text=True, timeout=20, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return []
    rows = [line.split(",") for line in output.splitlines() if line.count(",") == 1]
    free = {int(number): int(memory) for number, memory in rows if memory.strip().isdigit()}
    return [gpu for workers in (1, 2) for gpu, memory in free.items() if memory >= workers * WORKER_MB]
