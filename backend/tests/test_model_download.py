"""Downloading the local model with progress (shogai.model_download, TSK-009.5). A stand-in for local-llm.sh writes
.part files the way curl does; one test reads the real script's file list (no network)."""

import os
import signal
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shogai import local_runner, model_choices, model_download
from shogai.local_runner import SCRIPT, LocalRunner, RunnerError
from shogai.main import create_app
from shogai.model_download import DownloadError, ModelDownload

from test_model_choices import offline

FAKE = r"""#!/bin/sh
dir="$SHOGAI_MODELS_DIR"
case "$1" in
files) printf '1000\t%s/model.gguf\n400\t%s/mmproj.gguf\n' "$dir" "$dir" ;;
download)
  mkdir -p "$dir"
  echo "Downloading ..."
  for f in model.gguf:1000 mmproj.gguf:400; do
    name=${f%%:*}; size=${f##*:}
    [ -f "$dir/$name" ] && continue
    have=$(( $(cat "$dir/$name.part" 2>/dev/null | wc -c) ))
    while [ "$have" -lt "$size" ]; do
      head -c 100 /dev/zero >> "$dir/$name.part"; have=$((have + 100))
      if [ "${FAKE_FAIL_AT:-}" = "$have" ]; then echo "curl: (6) Could not resolve host" >&2; exit 6; fi
      if [ "${FAKE_BAD_SUM:-}" = 1 ]; then
        rm -f "$dir/$name.part"; echo "Downloaded $name has the wrong SHA256 and was deleted; run again" >&2; exit 1
      fi
      sleep "${FAKE_DELAY:-0.01}"
    done
    mv "$dir/$name.part" "$dir/$name"
  done
  echo "Model ready" ;;
serve) exec sleep 60 ;;
esac
"""


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "local-llm.sh"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    models = tmp_path / "models"
    monkeypatch.setenv("SHOGAI_MODELS_DIR", str(models))
    monkeypatch.setattr(local_runner.shutil, "which", lambda name: "/usr/local/bin/" + name)
    return SimpleNamespace(script=script, models=models)


def wait_for(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_download_reports_progress_until_ready(settings, fake):
    download = ModelDownload(settings, fake.script)
    status = download.status()
    assert status == {"state": "missing", "done_bytes": 0, "total_bytes": 1400, "files": ["model.gguf", "mmproj.gguf"],
                      "folder": str(fake.models), "error": None}
    download.start()
    seen = set()
    assert wait_for(lambda: seen.add(download.status()["done_bytes"]) or download.state() == "ready")
    assert len(seen) > 3 and download.status()["done_bytes"] == 1400  # it moved along the way
    assert "download started" in download.log_path.read_text() and download.ready()
    download.start()  # all there: nothing to do
    assert not download.running()


def test_a_failed_download_says_why_and_resumes(settings, fake, monkeypatch):
    download = ModelDownload(settings, fake.script)
    monkeypatch.setenv("FAKE_FAIL_AT", "500")
    download.start()
    assert wait_for(lambda: download.state() == "failed")
    status = download.status()
    assert status["done_bytes"] == 500 and "Hugging Face" in status["error"] and "continues" in status["error"]

    monkeypatch.delenv("FAKE_FAIL_AT")
    download.start()
    assert wait_for(lambda: download.state() == "ready")
    assert (fake.models / "model.gguf").stat().st_size == 1000  # resumed, not restarted: 500 + 500


def test_a_wrong_checksum_is_reported(settings, fake, monkeypatch):
    download = ModelDownload(settings, fake.script)
    monkeypatch.setenv("FAKE_BAD_SUM", "1")
    download.start()
    assert wait_for(lambda: download.state() == "failed")
    assert download.status()["error"] == "Downloaded model.gguf has the wrong SHA256 and was deleted; retry"


def test_pause_stops_curl_too_and_keeps_what_was_fetched(settings, fake, monkeypatch):
    download = ModelDownload(settings, fake.script)
    monkeypatch.setenv("FAKE_DELAY", "0.3")
    download.start()
    assert wait_for(lambda: download.status()["done_bytes"] >= 200)
    group = download.proc.pid
    download.stop()
    assert download.state() == "paused" and download.status()["error"] is None
    with pytest.raises(ProcessLookupError):
        os.killpg(group, 0)  # the whole group is gone, its children (curl) included
    size = (fake.models / "model.gguf.part").stat().st_size
    time.sleep(0.5)
    assert (fake.models / "model.gguf.part").stat().st_size == size


def test_the_app_starts_the_model_once_it_is_downloaded(settings, fake):
    s = settings.with_overrides(local_llm_url="http://127.0.0.1:9/v1", provider="local", desktop=True)
    runner = LocalRunner(s, script=fake.script)
    started = []
    runner.start = lambda context: started.append(context)
    runner.download.start()
    assert wait_for(lambda: started)
    assert started == [8192] and runner.download.state() == "ready"
    assert LocalRunner(settings, script=fake.script).download.on_ready is None  # from source: never by itself


def test_offline_mode_downloads_nothing(settings, fake):
    download = ModelDownload(settings.with_overrides(offline=True), fake.script)
    with pytest.raises(DownloadError, match="Offline mode"):
        download.start()
    assert not fake.models.exists()


def test_no_download_without_the_disk_space(settings, fake, monkeypatch):
    monkeypatch.setattr(model_download.shutil, "disk_usage", lambda _: SimpleNamespace(free=50 * 1024 * 1024))
    with pytest.raises(DownloadError, match="Not enough free disk space"):
        ModelDownload(settings, fake.script).start()


def test_the_model_starts_only_once_downloaded(settings, fake):
    s = settings.with_overrides(local_llm_url="http://127.0.0.1:9/v1", provider="local", desktop=True)
    runner = LocalRunner(s, script=fake.script)
    with pytest.raises(RunnerError, match="isn't downloaded"):
        runner.start(8192)
    assert "not downloaded yet" in runner.autostart()


def test_api_downloads_pauses_and_reports(settings, fake, monkeypatch):
    monkeypatch.setattr(model_choices, "local_status", offline)
    monkeypatch.setattr(local_runner, "SCRIPT", fake.script)
    monkeypatch.setenv("FAKE_DELAY", "0.2")
    s = settings.with_overrides(desktop=True, local_llm_url="http://127.0.0.1:9/v1")
    with TestClient(create_app(settings=s)) as c:
        health = c.get("/api/health").json()
        assert health["desktop"] is True and health["local_model"] == "missing"
        local = c.post("/api/models/local/download").json()["local"]
        assert local["download"]["state"] == "downloading" and local["download"]["total_bytes"] == 1400
        assert c.get("/api/health").json()["local_model"] == "downloading"
        local = c.delete("/api/models/local/download").json()["local"]
        assert local["download"]["state"] in {"paused", "missing"}  # what curl wrote before the pause stays
        c.post("/api/models/local/download")
        assert c.get("/api/health").json()["local_model"] == "downloading"
    # Stopping the server stops the download; the next one resumes it.
    assert ModelDownload(s, fake.script).state() in {"paused", "missing"}


def test_disk_full_and_http_errors_read_well(settings, fake):
    download = ModelDownload(settings, fake.script)
    assert "disk full" in download._explain(23) and "refused" in download._explain(22)


@pytest.mark.parametrize("vision, names", [("on", ["Qwen3.5-0.8B-Q4_K_M.gguf", "Qwen3.5-0.8B-mmproj-F16.gguf"]),
                                           ("off", ["Qwen3.5-0.8B-Q4_K_M.gguf"])])
def test_the_real_script_lists_its_pinned_files(settings, tmp_path, monkeypatch, vision, names):
    monkeypatch.setenv("SHOGAI_MODELS_DIR", str(tmp_path / "m"))
    monkeypatch.setenv("SHOGAI_LOCAL_LLM_VISION", vision)
    files = ModelDownload(settings, SCRIPT).files()
    assert [p.name for p, _ in files] == names and all(p.parent == tmp_path / "m" for p, _ in files)
    assert sum(size for _, size in files) == (737504352 if vision == "on" else 532517120)
    assert not (tmp_path / "m").exists()  # listing downloads nothing
