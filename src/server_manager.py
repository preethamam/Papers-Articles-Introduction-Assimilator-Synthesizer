# server_manager.py
import atexit
import logging
import os
import subprocess
import time
from typing import Iterable, Optional, Tuple
from urllib.parse import urlparse

import requests

import json
import subprocess

def _docker_inspect(id_or_name: str) -> dict:
    try:
        cp = subprocess.run(
            ["docker", "inspect", id_or_name],
            capture_output=True, text=True, check=True
        )
        data = json.loads(cp.stdout)
        return data[0] if data else {}
    except Exception:
        return {}

def _has_published_port(container_id: str, container_port: int) -> bool:
    info = _docker_inspect(container_id)
    ports = info.get("NetworkSettings", {}).get("Ports", {}) or {}
    key = f"{container_port}/tcp"
    bindings = ports.get(key)
    # bindings like: [{'HostIp': '0.0.0.0', 'HostPort': '8070'}]
    return bool(bindings)


# -------------------------- URL / health helpers --------------------------

def parse_host_port_from_url(url: str, default_port: int) -> Tuple[str, int]:
    """
    Accepts 'http://host:port' or 'http://host' or just 'host:port' / 'host'.
    Returns (host, port).
    """
    if "://" not in url:
        # allow bare host[:port]
        if ":" in url.rsplit("/", 1)[-1]:
            host, p = url.rsplit("/", 1)[-1].rsplit(":", 1)
            return host, int(p)
        return url, default_port
    u = urlparse(url)
    host = u.hostname or "localhost"
    port = u.port or default_port
    return host, int(port)


def is_server_running(host: str,
                      port: int,
                      extra_paths: Optional[Iterable[str]] = None,
                      timeout: float = 2.0) -> bool:
    """
    Check if a server responds 200 at base or known health endpoints.
    Tries:
      - http://host:port/
      - plus any paths in extra_paths (e.g., /api/isalive)
    """
    paths = [""] + list(extra_paths or [])
    for path in paths:
        url = f"http://{host}:{port}{path}"
        try:
            r = requests.get(url, timeout=timeout)
            if r.status_code == 200:
                return True
        except Exception:
            continue
    return False


# -------------------------- Docker helpers --------------------------

def docker_available() -> bool:
    try:
        cp = subprocess.run(["docker", "--version"], capture_output=True, text=True)
        return cp.returncode == 0
    except Exception:
        return False


def _docker_ps_by_ancestor(image: str) -> str:
    """Return container ID if a container for given ancestor image is running."""
    try:
        cp = subprocess.run(
            ["docker", "ps", "--filter", f"ancestor={image}", "--format", "{{.ID}}"],
            capture_output=True, text=True, check=False
        )
        return (cp.stdout or "").strip()
    except Exception:
        return ""


def _docker_stop(container_id: str) -> bool:
    try:
        if not container_id:
            return False
        subprocess.run(["docker", "stop", container_id], check=False)
        return True
    except Exception:
        return False


# -------------------------- GROBID control --------------------------

_DEFAULT_GROBID_IMAGE = "lfoppiano/grobid:0.8.0"

def start_grobid_server(host: str = "localhost",
                        port: int = 8070,
                        image: str = _DEFAULT_GROBID_IMAGE,
                        java_xmx: str = "4g",
                        map_admin_port: bool = True,
                        admin_port_host: Optional[int] = None,
                        wait_seconds: int = 60) -> bool:
    """
    Start (or fix) a GROBID 0.8.0 container so that http://host:port/api/isalive responds.
    If an existing container is found but not published/healthy, it is stopped and relaunched with proper -p.
    """
    # already healthy?
    if is_server_running(host, port, extra_paths=["/api/isalive"]):
        logging.info("GROBID already running at %s:%s", host, port)
        return True

    if not docker_available():
        logging.error("Docker not available. Please install/start Docker Desktop.")
        return False

    existing = _docker_ps_by_ancestor(image)

    # If a container exists but the host:port isn't published, stop it and relaunch.
    if existing and not _has_published_port(existing, 8070):
        logging.info("Found existing GROBID container without published ports; restarting with -p …")
        _docker_stop(existing)
        existing = ""

    # If a container exists with ports, wait briefly for health; else we'll relaunch anyway.
    if existing:
        logging.info("Reusing existing GROBID container (%s). Waiting for health…", existing)
        for _ in range(wait_seconds):
            if is_server_running(host, port, extra_paths=["/api/isalive"]):
                logging.info("GROBID is alive at %s:%s", host, port)
                return True
            time.sleep(1)
        # not healthy → restart properly
        logging.info("Existing container never became healthy, restarting…")
        _docker_stop(existing)

    # Launch fresh with correct port mappings
    admin_port = admin_port_host if (map_admin_port and admin_port_host) else (port + 1)
    run_args = [
        "docker", "run", "-d", "--rm",
        "-p", f"{port}:8070",
        "-e", f"JAVA_OPTS=-Xmx{java_xmx}",
    ]
    if map_admin_port:
        run_args += ["-p", f"{admin_port}:8071"]
    run_args += [image]

    try:
        logging.info("Starting GROBID: %s", " ".join(run_args))
        subprocess.run(run_args, check=True)
    except Exception as e:
        logging.error("Failed to start GROBID docker: %s", e)
        return False

    # Wait for health
    for _ in range(wait_seconds):
        if is_server_running(host, port, extra_paths=["/api/isalive"]):
            logging.info("GROBID is alive at %s:%s", host, port)
            return True
        time.sleep(1)

    logging.error("GROBID did not become healthy within %ss.", wait_seconds)
    return False


def stop_grobid_server(image: str = _DEFAULT_GROBID_IMAGE) -> bool:
    """
    Stop a running GROBID container (by ancestor image).
    """
    cid = _docker_ps_by_ancestor(image)
    if not cid:
        logging.info("No GROBID container to stop.")
        return False
    ok = _docker_stop(cid)
    if ok:
        logging.info("Stopped GROBID container %s.", cid)
    else:
        logging.warning("Failed to stop GROBID container %s.", cid)
    return ok


# -------------------------- ScienceParse (optional) --------------------------
# Stub/example. Fill in if you actually use a ScienceParse image.
_DEFAULT_SCIENCEPARSE_IMAGE = "allenai/science-parse:latest"  # example; may be deprecated

def start_scienceparser_server(host: str = "localhost",
                               port: int = 8080,
                               image: str = _DEFAULT_SCIENCEPARSE_IMAGE,
                               wait_seconds: int = 60) -> bool:
    if is_server_running(host, port, extra_paths=["/v1", "/alive"]):
        logging.info("ScienceParse already running at %s:%s", host, port)
        return True

    if not docker_available():
        logging.error("Docker not available. Cannot start ScienceParse.")
        return False

    existing = _docker_ps_by_ancestor(image)
    if not existing:
        try:
            subprocess.run(
                ["docker", "run", "-d", "--rm", "-p", f"{port}:8080", image],
                check=True
            )
        except Exception as e:
            logging.error("Failed to start ScienceParse docker: %s", e)
            return False

    for _ in range(wait_seconds):
        if is_server_running(host, port, extra_paths=["/v1", "/alive"]):
            logging.info("ScienceParse is alive at %s:%s", host, port)
            return True
        time.sleep(1)

    logging.error("ScienceParse did not become healthy within %ss.", wait_seconds)
    return False


def stop_scienceparser_server(image: str = _DEFAULT_SCIENCEPARSE_IMAGE) -> bool:
    cid = _docker_ps_by_ancestor(image)
    if not cid:
        logging.info("No ScienceParse container to stop.")
        return False
    ok = _docker_stop(cid)
    if ok:
        logging.info("Stopped ScienceParse container %s.", cid)
    else:
        logging.warning("Failed to stop ScienceParse container %s.", cid)
    return ok


# -------------------------- Unified entry points --------------------------

def ensure_server_running(extractor_type: str,
                          url_or_host: str,
                          port: Optional[int] = None,
                          **kwargs) -> bool:
    """
    Ensure a given extractor is up. extractor_type ∈ {'grobid','scienceparser'}.
    url_or_host can be a full URL or just a hostname.
    Extra kwargs are forwarded to the specific start_* function.
    """
    extractor_type = (extractor_type or "").lower()
    if extractor_type == "grobid":
        host, p = parse_host_port_from_url(url_or_host, default_port=8070) if port is None else (url_or_host, port)
        if is_server_running(host, p, extra_paths=["/api/isalive"]):
            return True
        return start_grobid_server(host=host, port=p, **kwargs)

    if extractor_type == "scienceparser":
        host, p = parse_host_port_from_url(url_or_host, default_port=8080) if port is None else (url_or_host, port)
        if is_server_running(host, p, extra_paths=["/v1", "/alive"]):
            return True
        return start_scienceparser_server(host=host, port=p, **kwargs)

    logging.error("Unknown extractor type: %s", extractor_type)
    return False


def stop_servers():
    """Stop all known extractor servers (best effort)."""
    stopped = False
    try:
        stopped = stop_grobid_server() or stopped
    except Exception:
        pass
    try:
        stopped = stop_scienceparser_server() or stopped
    except Exception:
        pass
    return stopped


def setup_server_cleanup():
    """Register an atexit hook to stop containers when the process exits."""
    atexit.register(stop_servers)
