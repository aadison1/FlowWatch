"""
scripts/48 — the one-command launcher.

Pinned: a stale dashboard build is never served. The launcher's first test
run found an August build still in web/build with http://localhost:8001
compiled in; served from the API at /app/ it would load and then talk to
nothing.
"""

import json
import os
import time
from importlib import import_module

serve = import_module("48_serve")


def _web(tmp_path, stamp=True, env=None):
    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "public").mkdir()
    (web / "src" / "App.js").write_text("x")
    (web / "package.json").write_text("{}")
    build = web / "build"
    build.mkdir()
    old = time.time() - 100
    for p in (web / "src" / "App.js", web / "package.json"):
        os.utime(p, (old, old))
    (build / "index.html").write_text("<html>")
    if stamp:
        (build / serve.STAMP).write_text(json.dumps(env or serve.BUILD_ENV))
    return web, build


def test_current_build_is_reused(tmp_path, monkeypatch):
    web, build = _web(tmp_path)
    monkeypatch.setattr(serve, "WEB", web)
    assert serve.build_is_current(build)


def test_unstamped_build_is_rebuilt(tmp_path, monkeypatch):
    """An old dev build has no stamp and may carry localhost:8001."""
    web, build = _web(tmp_path, stamp=False)
    monkeypatch.setattr(serve, "WEB", web)
    assert not serve.build_is_current(build)


def test_build_with_other_settings_is_rebuilt(tmp_path, monkeypatch):
    web, build = _web(tmp_path, env={"REACT_APP_API_URL": "http://localhost:8001",
                                     "PUBLIC_URL": ""})
    monkeypatch.setattr(serve, "WEB", web)
    assert not serve.build_is_current(build)


def test_source_edited_after_build_is_rebuilt(tmp_path, monkeypatch):
    web, build = _web(tmp_path)
    monkeypatch.setattr(serve, "WEB", web)
    future = time.time() + 100
    os.utime(web / "src" / "App.js", (future, future))
    assert not serve.build_is_current(build)
