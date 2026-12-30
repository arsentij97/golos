"""Runs llama.cpp's llama-server as a private local process that always dies together with the app."""
from __future__ import annotations

import ctypes
import hashlib
import http.client
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path

log = logging.getLogger(__name__)

RELEASE = "b13840"
_URL = f"https://github.com/ggml-org/llama.cpp/releases/download/{RELEASE}/"
# (sys.platform, machine) -> official archive and its SHA-256. Vulkan: works with old NVIDIA drivers, AMD and Intel.
_ARCHIVES = {
    ("win32", "amd64"): (f"llama-{RELEASE}-bin-win-vulkan-x64.zip",
                         "81bb7f120faa95af6f49fd82c02f6007a3d2ff74489e019e7c25abfbbf4bf499"),
    ("darwin", "arm64"): (f"llama-{RELEASE}-bin-macos-arm64.tar.gz",
                          "9b1d60fec5df3ca205b42aa62263c6ba0e7f21fd948fcd31d89eeb1482ade8be"),
}
_EXE = "llama-server.exe" if sys.platform == "win32" else "llama-server"
_CACHE = Path.home() / ".cache" / "golos" / f"llama-{RELEASE}"
_fetch_lock = threading.Lock()

Progress = Callable[[int, int], None]


def llama_binary(progress: Progress | None = None) -> Path:
    """Path of llama-server: the one bundled with the app, or a pinned official release downloaded once."""
    if bundle := getattr(sys, "_MEIPASS", None):
        bundled = Path(bundle) / "llama" / _EXE
        if bundled.is_file():
            return bundled
    with _fetch_lock:
        if not (_CACHE / _EXE).is_file():
            fetch(_CACHE, progress)
    return _CACHE / _EXE


def fetch(folder: Path, progress: Progress | None = None) -> None:
    """Download and verify the release for this computer and put the server with its libraries in `folder`."""
    try:
        name, sha256 = _ARCHIVES[sys.platform, platform.machine().lower()]
    except KeyError:
        raise RuntimeError("Для этого компьютера нет готовой сборки llama.cpp.") from None
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix="llama-") as tmp:
        archive = Path(tmp) / name
        digest = hashlib.sha256()
        with urllib.request.urlopen(_URL + name, timeout=30) as response, archive.open("wb") as out:
            total, done = int(response.headers.get("Content-Length") or 0), 0
            while block := response.read(1 << 18):
                out.write(block)
                digest.update(block)
                done += len(block)
                if progress:
                    progress(done, total)
        if digest.hexdigest() != sha256:
            raise RuntimeError("Загруженный файл llama.cpp повреждён. Попробуйте ещё раз.")
        unpacked = Path(tmp) / "unpacked"
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                z.extractall(unpacked)
        else:
            with tarfile.open(archive) as t:
                t.extractall(unpacked, filter="data")
        source = next(unpacked.rglob(_EXE)).parent
        keep = Path(tmp) / "keep"
        keep.mkdir()
        for item in source.iterdir():  # the other command line tools are not needed
            if item.name == _EXE or item.suffix in (".dll", ".dylib") or item.name.startswith("LICENSE"):
                shutil.move(item, keep / item.name)
        if folder.exists():
            shutil.rmtree(folder)
        keep.rename(folder)


def gpus() -> list[tuple[str, int, int]]:
    """(name, total MiB, free MiB) of every GPU llama.cpp can use."""
    try:
        result = subprocess.run([str(llama_binary()), "--list-devices"], capture_output=True, timeout=30,
                                stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        log.warning("could not list GPUs: %s", error)
        return []
    text = (result.stdout + result.stderr).decode("utf-8", "replace")
    found = re.findall(r"^\s+(?:Vulkan|MTL|Metal)\d*: (.+) \((\d+) MiB, (\d+) MiB free\)", text, re.MULTILINE)
    return [(name, int(total), int(free)) for name, total, free in found]


class LlamaServer:
    """One model behind http://127.0.0.1:<free port>. Requests need the random `api_key`; `post` adds it."""

    def __init__(self, model: Path, mmproj: Path | None = None, args: Sequence[str] = ()):
        self.model, self.mmproj, self.args = Path(model), mmproj, list(args)
        self.port = 0
        self.api_key = ""
        self._process: subprocess.Popen | None = None
        self._watchdog: subprocess.Popen | None = None
        self._output = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 120) -> None:
        """Start and wait until the model is loaded."""
        self.stop()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.api_key = secrets.token_urlsafe(24)
        command = [str(llama_binary()), "-m", str(self.model), "--host", "127.0.0.1", "--port", str(self.port),
                   "--offline", "--no-ui", "--no-slots", "--parallel", "1", "--cache-ram", "0"]
        if self.mmproj:
            command += ["--mmproj", str(self.mmproj)]
        command += [str(a) for a in self.args]
        # Only our own arguments count: LLAMA_ARG_* set for some other tool must not change this server.
        environment = {k: v for k, v in os.environ.items() if not k.startswith(("LLAMA_", "MTMD_"))}
        environment["LLAMA_API_KEY"] = self.api_key  # not on the command line, where every program can read it
        self._output = tempfile.TemporaryFile()
        self._process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=self._output, stderr=self._output,
                                         env=environment, creationflags=_NO_WINDOW)
        try:
            self._watchdog = _die_with_parent(self._process)
            deadline = time.monotonic() + timeout
            while not self._healthy():
                if self._process.poll() is not None:
                    raise RuntimeError(f"llama-server завершился с кодом {self._process.returncode}: {self._last_output()}")
                if time.monotonic() > deadline:
                    raise RuntimeError(f"llama-server не запустился за {timeout:.0f} с: {self._last_output()}")
                time.sleep(0.05)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        process, watchdog, output = self._process, self._watchdog, self._output
        self._process = self._watchdog = self._output = None
        for child in (watchdog, process):
            if child is not None:
                child.kill()
                child.wait()
                if child.stdin:
                    child.stdin.close()
        if output is not None:
            output.close()

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def post(self, path: str, body: dict, timeout: float = 30) -> dict:
        """Send JSON and return the JSON answer. Raises OSError (also for timeouts and HTTP errors)."""
        # http.client on purpose: urllib would send this through a system proxy.
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            connection.request("POST", path, json.dumps(body).encode(),
                               {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"})
            response = connection.getresponse()
            data = response.read()
        except http.client.HTTPException as error:
            raise OSError(f"llama-server: {error!r}") from error
        finally:
            connection.close()
        if response.status != 200:
            raise OSError(f"llama-server: HTTP {response.status} {data[:300]!r}")
        return json.loads(data)

    def _healthy(self) -> bool:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request("GET", "/health")
            return connection.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    def _last_output(self) -> str:
        self._output.seek(0, os.SEEK_END)
        self._output.seek(max(0, self._output.tell() - 1500))
        return self._output.read().decode("utf-8", "replace").strip()


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_job = None  # Windows closes this handle when the app ends in any way, and that kills everything in the job


def _die_with_parent(process: subprocess.Popen) -> subprocess.Popen | None:
    if sys.platform != "win32":
        # The pipe closes when this app disappears; `read` then returns and the server is killed.
        return subprocess.Popen(["/bin/sh", "-c", 'read _; kill -9 "$0"', str(process.pid)], stdin=subprocess.PIPE)
    global _job
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    if _job is None:
        job = kernel32.CreateJobObjectW(None, None)
        limits = _JobLimits()
        limits.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        _job = job
    if not kernel32.AssignProcessToJobObject(_job, int(process._handle)):
        raise ctypes.WinError(ctypes.get_last_error())
    return None


class _JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION"""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


if __name__ == "__main__":  # python -m golos.llama <folder>: get the files to bundle into the app
    fetch(Path(sys.argv[1]))
