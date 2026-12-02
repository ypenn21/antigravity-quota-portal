"""Tests for the Antigravity 2.0 plugin manifest and Web UI sidecar configuration."""

import importlib.util
import json
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SIDECAR_DIR = REPO_ROOT / "sidecars" / "quota_portal"


def _load_run_sidecar():
    spec = importlib.util.spec_from_file_location("run_sidecar", SIDECAR_DIR / "run_sidecar.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plugin_manifest_valid():
    manifest_path = REPO_ROOT / "plugin.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["name"] == "antigravity-quota-portal"
    assert manifest["displayName"]
    assert manifest["description"]
    assert (REPO_ROOT / manifest["logo"]).is_file()
    assert len(manifest.get("suggestedPrompts", [])) <= 3


def test_sidecar_manifest_valid():
    sidecar_path = SIDECAR_DIR / "sidecar.json"
    assert sidecar_path.is_file()
    cfg = json.loads(sidecar_path.read_text(encoding="utf-8"))

    assert cfg["command"] == "/bin/sh"
    assert cfg["args"] == ["start.sh"]
    assert cfg["has_web_ui"] is True
    views = cfg["ui_config"]["views"]
    assert len(views) == 1
    assert views[0]["entrypoint"] == "SIDECAR_UI_ENTRYPOINT_AUX_PANE"
    assert views[0]["path"] == "/"

    start_script = SIDECAR_DIR / "start.sh"
    assert start_script.is_file()
    assert os.access(start_script, os.X_OK)


def test_resolve_port_priority(monkeypatch):
    mod = _load_run_sidecar()
    for var in ("ANTIGRAVITY_SIDECAR_WEB_PORT", "SIDECAR_PORT", "ANTIGRAVITY_SIDECAR_PORT", "PORT"):
        monkeypatch.delenv(var, raising=False)
    assert mod.resolve_port() == 8080

    monkeypatch.setenv("PORT", "9001")
    assert mod.resolve_port() == 9001

    monkeypatch.setenv("ANTIGRAVITY_SIDECAR_PORT", "9002")
    assert mod.resolve_port() == 9002

    monkeypatch.setenv("SIDECAR_PORT", "9003")
    assert mod.resolve_port() == 9003

    monkeypatch.setenv("ANTIGRAVITY_SIDECAR_WEB_PORT", "54601")
    assert mod.resolve_port() == 54601


def test_resolve_host_priority(monkeypatch):
    mod = _load_run_sidecar()
    for var in ("SIDECAR_HOST", "HOST"):
        monkeypatch.delenv(var, raising=False)
    assert mod.resolve_host() == "127.0.0.1"

    monkeypatch.setenv("HOST", "0.0.0.0")
    assert mod.resolve_host() == "0.0.0.0"

    monkeypatch.setenv("SIDECAR_HOST", "127.0.0.1")
    assert mod.resolve_host() == "127.0.0.1"


def test_healthz_endpoint(client):
    res = client.get("/healthz")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_sidecar_preload_and_bridge_routes(client):
    preload_res = client.get("/preload.js")
    assert preload_res.status_code == 200
    assert "javascript" in preload_res.headers["content-type"]

    bridge_res = client.get("/sidecar-bridge.js")
    assert bridge_res.status_code == 200
    assert "window.sidecar.fetch" in bridge_res.text

    root_res = client.get("/")
    assert root_res.status_code == 200
    assert '<script src="/preload.js"></script>' in root_res.text
    assert '<script src="/sidecar-bridge.js"></script>' in root_res.text
    assert '<script type="module" crossorigin src="/assets/' not in root_res.text
