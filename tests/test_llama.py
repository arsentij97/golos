import hashlib
import io
import subprocess
import sys
import tarfile
import time
import zipfile

import pytest

from golos import llama
from golos.llama import LlamaServer


def running(pid):
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
        return str(pid).encode() in out
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def wait_until(condition, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_every_archive_is_pinned():
    for name, sha256 in llama._ARCHIVES.values():
        assert llama.RELEASE in name and len(sha256) == 64


@pytest.fixture
def release(tmp_path, monkeypatch):
    """A tiny fake release served instead of the real download."""
    data = io.BytesIO()
    names = [llama._EXE, "llama.dll", "libllama.dylib", "llama-cli.exe", "LICENSE"]
    if sys.platform == "win32":
        name = "fake.zip"
        with zipfile.ZipFile(data, "w") as z:
            for n in names:
                z.writestr(n, "x")
    else:
        name = "fake.tar.gz"
        with tarfile.open(fileobj=data, mode="w:gz") as t:
            for n in names:
                info = tarfile.TarInfo(f"llama-x/{n}")
                info.size = 1
                t.addfile(info, io.BytesIO(b"x"))
    content = data.getvalue()

    class Response(io.BytesIO):
        headers = {"Content-Length": str(len(content))}

    monkeypatch.setattr(llama.urllib.request, "urlopen", lambda *a, **k: Response(content))
    monkeypatch.setattr(llama.platform, "machine", lambda: "test")
    sha256 = hashlib.sha256(content).hexdigest()
    monkeypatch.setitem(llama._ARCHIVES, (sys.platform, "test"), (name, sha256))
    return name, content


def test_fetch_keeps_only_the_server(release, tmp_path):
    seen = []
    llama.fetch(tmp_path / "out", lambda done, total: seen.append((done, total)))
    assert {p.name for p in (tmp_path / "out").iterdir()} == {llama._EXE, "llama.dll", "libllama.dylib", "LICENSE"}
    assert seen[-1] == (len(release[1]), len(release[1]))


def test_fetch_rejects_a_changed_file(release, tmp_path, monkeypatch):
    monkeypatch.setitem(llama._ARCHIVES, (sys.platform, "test"), (release[0], "0" * 64))
    with pytest.raises(RuntimeError, match="повреждён"):
        llama.fetch(tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_child_dies_when_the_app_is_killed():
    """The app is terminated without a chance to clean up, as in a crash."""
    code = (
        "import subprocess, sys, time; from golos import llama;"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL,"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL);"
        "w = llama._die_with_parent(p); print(p.pid, flush=True); time.sleep(60)"
    )
    app = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    pid = int(app.stdout.readline())
    assert running(pid)
    app.kill()
    app.wait()
    app.stdout.close()
    assert wait_until(lambda: not running(pid))


@pytest.mark.slow
def test_bad_model_is_reported(tmp_path):
    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"not a model")
    server = LlamaServer(bad)
    with pytest.raises(RuntimeError, match="завершился"):
        server.start(timeout=30)
    assert not server.alive()
