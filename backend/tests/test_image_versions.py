"""Newer versions of container images: comparing tags, asking a registry, and writing one into the workspace."""
import httpx
import pytest
import yaml
from test_api import env  # noqa: F401

from proxer.engine import imageversions
from proxer.engine.imageversions import Registry, RegistryError, images_in, newer, parse_ref, raise_tags, rewrite
from proxer.engine.updates import Container


# --- tags ------------------------------------------------------------------------------------------------
def test_parse_ref():
    assert parse_ref("nginx") == ("registry-1.docker.io", "library/nginx", "", "")
    assert parse_ref("docker.io/a/b:1") == ("registry-1.docker.io", "a/b", "1", "")
    assert parse_ref("reg.example.com:5000/a:1@sha256:ab") == ("reg.example.com:5000", "a", "1", "sha256:ab")
    assert parse_ref("nginx:1").name == "nginx" and parse_ref("ghcr.io/a/b:v1").name == "ghcr.io/a/b"
    for bad in ("", "a/b:x y", "evil.example/../x:1", "${IMAGE}"):
        assert parse_ref(bad) is None, bad


@pytest.mark.parametrize("image, tags, want", [
    ("a/b:v4.0.1", ["v4.0.2", "v4.1.0", "v5.0.0", "v4.0.1", "v5.0.0-rc1", "4.9.9", "v6", "latest"],
     [("v4.1.0", False), ("v5.0.0", True)]),
    ("nginx:1.27-alpine", ["1.29-alpine", "1.30", "1.28-alpine3.20", "2.0-alpine"],
     [("1.29-alpine", False), ("2.0-alpine", True)]),
    ("a/b:1.9", ["1.10", "1.2"], [("1.10", False)]),  # numbers, not text
    ("a/b:3", ["20260101", "4"], [("4", True)]),  # a date is no version of it
    ("a/b:2024.1.2", ["2024.2.0", "2025.1.0"], [("2024.2.0", False), ("2025.1.0", True)]),
    ("lscr.io/x/y:1.2.3-ls10", ["1.2.3-ls11"], [("1.2.3-ls11", False)]),
    ("postgres:17.1", ["17.2", "18.0"], [("17.2", False)]),  # a database never offers another major version
    ("ghcr.io/x/postgres:16.1", ["18.0"], []),
    ("pgvector/pgvector:0.8.0-pg17", ["0.8.1-pg17", "0.8.2-pg18"], [("0.8.1-pg17", False)]),
    ("a/b:latest", ["2.0"], []), ("a/b", ["2.0"], []), ("a/b:3a91bc", ["4a91bc"], []),
    ("a/b:1.0@sha256:ab", ["1.1"], []),
])
def test_newer(image, tags, want):
    assert [(n["tag"], n["major"]) for n in newer(image, tags)] == want


# --- the registry ----------------------------------------------------------------------------------------
def _registry(handler):
    asked = []

    def answer(request):
        asked.append(request)
        return handler(request)
    r = Registry(httpx.MockTransport(answer))
    r.asked = asked
    return r


def test_registry_token_pages_and_cache():
    def handler(q):
        if q.url.host == "auth.example.com":
            assert "authorization" not in q.headers and q.url.params["scope"] == "repository:a/b:pull"
            return httpx.Response(200, json={"token": "t0"})
        if q.headers.get("authorization") != "Bearer t0":
            return httpx.Response(401, headers={
                "www-authenticate": 'Bearer realm="https://auth.example.com/token",service="reg"'})
        if q.url.params.get("last"):
            return httpx.Response(200, json={"tags": ["1.1"]})
        return httpx.Response(200, json={"tags": ["1.0", 5, "bad tag"]},
                              headers={"link": '</v2/a/b/tags/list?last=1.0>; rel="next"'})
    r = _registry(handler)
    assert r.tags(parse_ref("reg.example.com/a/b:1.0")) == ["1.0", "1.1"]
    n = len(r.asked)
    assert r.tags(parse_ref("reg.example.com/a/b:9")) == ["1.0", "1.1"] and len(r.asked) == n


def test_registry_token_stays_with_its_registry():
    def handler(q):
        if q.url.host == "auth.example.com":
            return httpx.Response(200, json={"token": "t0"})
        if q.url.host == "cdn.example.com":
            assert "authorization" not in q.headers
            return httpx.Response(200, json={"tags": ["2"]})
        if "authorization" not in q.headers:
            return httpx.Response(401, headers={"www-authenticate": 'Bearer realm="https://auth.example.com/t"'})
        return httpx.Response(307, headers={"location": "https://cdn.example.com/list"})
    assert _registry(handler).tags(parse_ref("reg.example.com/a/b:1")) == ["2"]


@pytest.mark.parametrize("answer, words", [
    (httpx.Response(401, headers={"www-authenticate": "Basic realm=x"}), "no access"),
    (httpx.Response(403), "no access"), (httpx.Response(404), "does not have this image"),
    (httpx.Response(429), "rate limit"), (httpx.Response(500), "HTTP 500"),
    (httpx.Response(200, text="<html>"), "not readable"),
    (httpx.Response(302, headers={"location": "http://reg.example.com/x"}), "without HTTPS"),
    (httpx.Response(200, json={"tags": []}, headers={"link": '<https://other.example.com/x>; rel="next"'}),
     "somewhere else"),
])
def test_registry_errors(answer, words):
    with pytest.raises(RegistryError, match=words):
        _registry(lambda q: answer).tags(parse_ref("reg.example.com/a/b:1"))


def test_look_asks_only_for_fixed_versions():
    def handler(q):
        return httpx.Response(200, json={"tags": ["1.1"]}) if "/a/b/" in q.url.path else httpx.Response(404)
    r = _registry(handler)
    cts = [Container(name=str(i), image=image, image_id="x", status=status) for i, (image, status) in enumerate([
        ("reg.example.com/a/b:1.0", "current"), ("reg.example.com/a/c:1.0", "current"),
        ("reg.example.com/a/d:latest", "current"), ("own:1.0", "local")])]
    imageversions.look(cts, r)
    assert cts[0].newer == [{"tag": "1.1", "major": False}] and cts[0].version_note == ""
    assert cts[1].newer == [] and "does not have" in cts[1].version_note
    assert len(r.asked) == 2 and not cts[2].version_note and not cts[3].version_note


# --- writing ---------------------------------------------------------------------------------------------
COMPOSE = """\
services:
  # image: a/web:1.0
  web:
    image: "a/web:1.0"  # keep me
  worker:
    image: a/worker:${VERSION}
  more:
    image: a/more:${MORE:-1.0}
  other:
    image: b/other:1.0
"""


def test_rewrite_changes_only_the_tag():
    wanted = {f"a/{n}": ("1.0", "1.1") for n in ("web", "worker", "more")}
    text, dotenv = rewrite(COMPOSE, "# the version\nVERSION=1.0\nKEY=abc\n", wanted)
    assert text == COMPOSE.replace('"a/web:1.0"', '"a/web:1.1"').replace(":-1.0", ":-1.1")
    assert dotenv == "# the version\nVERSION=1.1\nKEY=abc\n"
    assert images_in(text, dotenv) == ["a/web:1.1", "a/worker:1.1", "a/more:1.1", "b/other:1.0"]
    assert rewrite(COMPOSE, "VERSION=0.9\n", {"a/worker": ("1.0", "1.1")}) == (COMPOSE, "VERSION=0.9\n")


def test_raise_tags_of_an_app():
    inputs = {"compose": COMPOSE, "env": "VERSION=1.0"}
    assert "a/web:1.2" in raise_tags(inputs, {"a/web": "1.2"})["compose"]
    assert raise_tags(inputs, {"a/web": "0.9"}) == inputs  # the set has caught up
    assert raise_tags({"image": "a/x:1.0"}, {"a/x": "1.1"}) == {"image": "a/x:1.1"}


# --- the API ---------------------------------------------------------------------------------------------
STACK = """\
services:
  web: {}
  server:
    image: ghcr.io/pics/server:v1.0.0
  ml:
    image: ghcr.io/pics/ml:v1.0.0
  cache:
    image: valkey:8.0
"""
SET = {"id": "pics", "name": "Pics", "version": "1.0.0",
       "modules": [{"id": "compose-app", "inputs": {"name": "{{ app.id }}", "compose": STACK}}]}


def _ct(name, image, project, *tags):
    return {"name": name, "image": image, "image_id": "x", "project": project, "service": name, "state": "running",
            "status": "current", "note": "", "newer": [{"tag": t, "major": t[1] != "1"} for t in tags]}


def _report(c, project, vm="web"):
    c.main.store.save_update(vm, {"vm": vm, "checked": 1, "containers": [
        _ct("server", "ghcr.io/pics/server:v1.0.0", project, "v1.1.0", "v2.0.0"),
        _ct("ml", "ghcr.io/pics/ml:v1.0.0", project, "v1.1.0"),
        _ct("cache", "valkey:8.0", project, "8.1")]})


@pytest.fixture
def c(env):  # noqa: F811
    vm = {"name": "web", "vmid": 120, "baseline": False, "modules": [],
          "networks": [{"bridge": "vmbr0", "mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}]}
    assert env.post("/api/vms", json=vm).status_code == 201
    return env


def _post(c, container="server", tag="v1.1.0", preview=False, machine="web"):
    return c.post("/api/image-updates" + ("/preview" if preview else ""),
                  json={"machine": machine, "container": container, "tag": tag})


def _changes(r):
    return [(x["image"], x["from"], x["to"]) for x in r.json()["place"]["changes"]]


def test_take_over_in_an_app(c):
    spec = yaml.safe_load((c.ws / "modules/compose-app/module.yaml").read_text())
    spec["instances"] = "name"
    assert c.put("/api/modules/compose-app", json={"spec": spec}).status_code == 200
    assert c.put("/api/app-sets/pics", json={"yaml": yaml.safe_dump(SET)}).status_code == 200
    r = c.post("/api/apps", json={"app": {"id": "pics", "set": "pics", "version": "1.0.0", "machine": "web",
                                          "values": {}}})
    assert r.status_code == 201, r.text
    _report(c, "pics")
    store, head = c.main.store, c.main.store.head()
    r = _post(c, preview=True)
    assert r.status_code == 200 and not r.json()["saved"] and store.head() == head, r.text
    r = _post(c)
    assert r.json()["saved"] and r.json()["backup"]
    assert r.json()["run"] == {"action": "app-install", "target": "pics"}
    # the machine learning part has the same version and publisher: they are released together
    assert _changes(r) == [("ghcr.io/pics/server", "v1.0.0", "v1.1.0"), ("ghcr.io/pics/ml", "v1.0.0", "v1.1.0")]
    assert store.get_app("pics").images == {"ghcr.io/pics/server": "v1.1.0", "ghcr.io/pics/ml": "v1.1.0"}
    compose = dict((k, i) for k, i, _ in store.selections(store.get_vm("web")))["compose-app@pics"]["compose"]
    assert images_in(compose) == ["ghcr.io/pics/server:v1.1.0", "ghcr.io/pics/ml:v1.1.0", "valkey:8.0"]
    again = _post(c)
    assert again.status_code == 409 and "already saved" in again.json()["detail"]


def test_take_over_a_version_only_one_part_has(c):
    vm = c.get("/api/vms/web").json()["vm"]
    vm["modules"] = [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK}}]
    assert c.put("/api/vms/web", json=vm).status_code == 200
    _report(c, "pics")
    r = _post(c, tag="v2.0.0")
    assert r.status_code == 200, r.text
    assert _changes(r) == [("ghcr.io/pics/server", "v1.0.0", "v2.0.0")]
    assert r.json()["place"]["kind"] == "machine" and not r.json()["backup"]
    assert r.json()["run"] == {"action": "configure", "target": "web"}
    text = c.main.store.get_vm("web").modules[0].inputs["compose"]
    assert text == STACK.replace("server:v1.0.0", "server:v2.0.0")


def test_take_over_in_a_job(c):
    vm = c.get("/api/vms/web").json()["vm"] | {"name": "db", "vmid": 121}
    vm["networks"][0]["address"] = "10.0.0.6/24"
    assert c.post("/api/vms", json=vm).status_code == 201
    step = {"name": "Stack", "action": "configure", "hosts": {"names": ["web", "db"]},
            "modules": [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK}}]}
    r = c.put("/api/job-defs/pics", json={"id": "pics", "name": "Pics", "stages": [{"name": "s", "steps": [step]}]})
    assert r.status_code in (200, 201), r.text
    _report(c, "pics")
    r = _post(c, "cache", "8.1")
    assert r.status_code == 200, r.text
    assert r.json()["place"]["also"] == ["db"] and r.json()["run"] == {"job": "pics"}
    assert "valkey:8.1" in c.main.store.get_jobdef("pics").stages[0].steps[0].modules[0].inputs["compose"]


def test_what_cannot_be_taken_over(c):
    _report(c, "pics")
    r = _post(c)
    assert r.status_code == 409 and "does not manage this container's version" in r.json()["detail"]
    assert _post(c, tag="v9.9.9").status_code == 422  # only what the check found
    assert _post(c, container="nope").status_code == 404 and _post(c, machine="nope").status_code == 404
    b = {"enabled": True, "modules": [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK}}]}
    assert c.put("/api/baseline", json=b).status_code == 200
    vm = c.get("/api/vms/web").json()["vm"] | {"baseline": True}
    assert c.put("/api/vms/web", json=vm).status_code == 200
    r = _post(c)
    assert r.status_code == 409 and "baseline" in r.json()["detail"]


def test_an_app_file_takes_only_versions():
    from pydantic import ValidationError

    from proxer.models import App
    ok = {"id": "a", "set": "s", "version": "1.0.0", "machine": "web", "values": {}}
    assert App(**ok, images={"ghcr.io/a/b": "v1.2"}).images
    for bad in ({"a/b": "x y"}, {"a/b": "1\nprivileged: true"}, {"a/b": ""}):
        with pytest.raises(ValidationError):
            App(**ok, images=bad)
