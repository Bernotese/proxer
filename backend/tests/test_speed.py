"""What makes the pages fast must not change what they show: results kept by content, compression."""
from __future__ import annotations

import subprocess

import pytest
import yaml
from test_api import env  # noqa: F401  (the API fixture)

from proxer import yamlcache
from proxer.engine import appsets, modules


def test_yaml_is_kept_by_content_and_every_caller_gets_a_copy():
    text = "name: web01\ntags: [a, b]\n"
    first = yamlcache.load(text)
    first["tags"].append("mine")
    assert yamlcache.load(text) == {"name": "web01", "tags": ["a", "b"]}
    assert yamlcache.load(text.replace("web01", "web02"))["name"] == "web02"


def test_yaml_errors_are_those_of_safe_load():
    text = "a: [1, 2\nb: }\n"
    with pytest.raises(yaml.YAMLError) as want:
        yaml.safe_load(text)
    for read in (yamlcache.load, yamlcache.parse):
        with pytest.raises(yaml.YAMLError) as got:
            read(text)
        assert str(got.value) == str(want.value)


def test_yaml_cache_stays_small(monkeypatch):
    monkeypatch.setattr(yamlcache, "MAX_BYTES", yamlcache._size + 4000)
    for i in range(200):
        assert yamlcache.load(f"n: {i}\npad: {'x' * 40}\n")["n"] == i
    assert yamlcache._size <= yamlcache.MAX_BYTES


def test_a_slow_pattern_is_asked_once_per_value(monkeypatch):
    calls = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(1) or real(*a, **k))
    pattern = r"([a-z]+\.)+speedtest"
    assert [modules.pattern_matches(pattern, t) for t in ("a.speedtest", "a.speedtest", "nope", "nope")] == [
        True, True, False, False]
    assert len(calls) == 2


def test_an_app_set_is_linted_again_when_a_file_changes(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(appsets, "lint_set", lambda aset, folder: seen.append(1) or [f"n{len(seen)}"])
    lint = lambda: appsets._lint_once(None, tmp_path, appsets._content(tmp_path))  # noqa: E731
    (tmp_path / "compose.yaml").write_text("services: {}")
    assert lint() == lint() == ["n1"]
    old = appsets._content(tmp_path)
    (tmp_path / "compose.yaml").write_text("services: {a: {}}")
    assert appsets._lint_once(None, tmp_path, b"saved in between") == ["n2"]
    assert b"saved in between" not in appsets._linted
    assert lint() == ["n3"] and old != appsets._content(tmp_path)
    (tmp_path / "link").symlink_to(tmp_path / "gone")  # not plain files: linted every time, never an error
    assert appsets._content(tmp_path) is None and lint() == ["n4"] and lint() == ["n5"]


def test_a_killed_pattern_process_is_asked_again(monkeypatch):
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, -15))
    assert not modules.pattern_matches(r"([a-z]+\.)+killedtest", "a.killedtest")
    monkeypatch.setattr(subprocess, "run", real)
    assert modules.pattern_matches(r"([a-z]+\.)+killedtest", "a.killedtest")


def test_long_answers_are_compressed(env):  # noqa: F811
    r = env.get("/api/schema/vm", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip" and r.json()["title"]
    for no in ("identity", "gzip;q=0, identity"):
        assert "content-encoding" not in env.get("/api/schema/vm", headers={"Accept-Encoding": no}).headers
