"""Newer versions of container images: comparing tags, asking a registry, and writing one into the workspace."""
import httpx
import pytest
import yaml
from test_access import group
from test_api import env  # noqa: F401
from test_security import _login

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
    (httpx.Response(200, text="<html>"), "not readable"), (httpx.Response(200, json={"tags": 1}), "not readable"),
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


def test_which_addresses_are_asked():
    at = {"reg.lab.example": "10.0.0.5", "pub.example.com": "93.184.216.34", "inside.lab.example": "10.0.0.6",
          "self.example.com": "127.0.0.1", "meta.example.com": "169.254.169.254",
          "mapped.example.com": "::ffff:127.0.0.1"}
    asked = []

    def handler(q):
        asked.append((q.url.host, q.headers["host"], q.extensions.get("sni_hostname")))
        if q.headers["host"] == "pub.example.com":
            return httpx.Response(307, headers={"location": "https://inside.lab.example/x"})
        return httpx.Response(200, json={"tags": ["2"]})
    r = Registry(httpx.MockTransport(handler), lambda host, port: [at[host]])
    # a registry of the lab is fine; one that sends Proxer into the lab, or to itself, is not
    assert r.tags(parse_ref("reg.lab.example/a/b:1")) == ["2"]
    assert asked == [("10.0.0.5", "reg.lab.example", "reg.lab.example")]
    for name in ("pub.example.com", "self.example.com", "meta.example.com", "mapped.example.com"):
        with pytest.raises(RegistryError, match="does not ask"):
            r.tags(parse_ref(f"{name}/a/b:1"))
    assert [a[0] for a in asked[1:]] == ["93.184.216.34"]


def test_a_slow_registry_and_a_cancelled_run(monkeypatch):
    r = _registry(lambda q: httpx.Response(200, json={"tags": ["2"]}))
    with pytest.raises(RegistryError, match="cancelled"):
        r.tags(parse_ref("reg.example.com/a/b:1"), lambda: True)
    monkeypatch.setattr(imageversions, "LOOK_FOR", -1)
    with pytest.raises(RegistryError, match="in time"):
        r.tags(parse_ref("reg.example.com/a/b:1"))
    assert r.asked == []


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


@pytest.mark.parametrize("image, dotenv, new, want, env_after", [
    ("a/web:v${V:-1.0}-alpine", "", "v1.1-alpine", "a/web:v${V:-1.1}-alpine", ""),
    ("a/web:v$V-alpine", "V=1.0", "v1.1-alpine", "a/web:v$V-alpine", "V=1.1"),
    ("a/web:${V1:-1}", "V2=0.9", "2", "a/web:${V1:-2}", "V2=0.9"),  # not the name of the variable
    ("a/web:${A}.${B}", "A=1\nB=0", "1.1", "a/web:1.1", "A=1\nB=0"),
    ("a/web:${V}", "V=1.0\nURL=x/${V}", "1.1", "a/web:1.1", "V=1.0\nURL=x/${V}"),
])
def test_rewrite_a_tag_with_variables(image, dotenv, new, want, env_after):
    text = f"services:\n  web:\n    image: {image}\n"
    old = parse_ref(images_in(text, dotenv)[0]).tag
    assert rewrite(text, dotenv, {"a/web": (old, new)}) == (text.replace(image, want), env_after)


def test_a_variable_of_another_image_stays():
    text = "services:\n  a:\n    image: a/web:${V}\n  b:\n    image: b/other:${V}\n"
    assert rewrite(text, "V=1.0", {"a/web": ("1.0", "1.1")}) == (text.replace("a/web:${V}", "a/web:1.1"), "V=1.0")
    both = {"a/web": ("1.0", "1.1"), "b/other": ("1.0", "1.1")}
    assert rewrite(text, "V=1.0", both) == (text, "V=1.1")


def test_a_version_in_the_env_file_is_an_update_of_the_app():
    from proxer.engine import appupdate
    from proxer.engine.appsets import Derived, Placed
    from proxer.models import App, ModuleSelection

    def found(version):
        inputs = {"compose": "services:\n  web:\n    image: a/web:${V}\n", "env": f"V={version}"}
        return Derived([Placed("web", ModuleSelection(id="compose-app@x", inputs=inputs))], [], [])
    app = App(id="x", set="x", version="1.0.0", machine="web")
    record = appupdate.record(app, found("1.0"))
    assert appupdate.compare(record, app, found("1.0")) is None
    assert appupdate.compare(record, app, found("1.1")).images == [("web", "a/web:1.0", "a/web:1.1")]
    # a record of an earlier Proxer has the variable in it: that alone is no update
    record["images"] = {k: "a/web:${V}" for k in record["images"]}
    assert appupdate.compare(record, app, found("1.0")) is None
    assert appupdate.compare(record, app.model_copy(update={"images": {"a/web": "1.1"}}), found("1.1"))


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
    assert r.json()["back_up"] == ["web", "db"]  # the job changes both
    assert r.json()["place"]["also"] == ["db"] and r.json()["run"] == {"job": "pics"}
    assert "valkey:8.1" in c.main.store.get_jobdef("pics").stages[0].steps[0].modules[0].inputs["compose"]


def test_a_job_that_only_checks_brings_no_version(c):
    step = {"name": "Look", "action": "check", "hosts": {"names": ["web"]},
            "modules": [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK}}]}
    r = c.put("/api/job-defs/look", json={"id": "look", "name": "x", "stages": [{"name": "s", "steps": [step]}]})
    assert r.status_code == 200, r.text
    _report(c, "pics")
    assert _post(c, preview=True).status_code == 409


def test_a_limited_account_and_a_changed_place(c):
    vm = c.get("/api/vms/web").json()["vm"]
    vm["modules"] = [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK}}]
    assert c.put("/api/vms/web", json=vm).status_code == 200
    assert c.post("/api/vms", json=vm | {"name": "db", "vmid": 121, "networks": [
        vm["networks"][0] | {"address": "10.0.0.6/24"}]}).status_code == 201
    for name in ("web", "db"):
        _report(c, "pics", name)
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["web"], "read", "run")
    with _login(c, "olga", "olga-password") as olga:
        assert _post(olga, machine="db").status_code == 403
        seen = _post(olga, preview=True).json()["place"]
        body = {"machine": "web", "container": "server", "tag": "v1.1.0"}
        r = olga.post("/api/image-updates", json=body | {"place": seen | {"module": "another"}})
        assert r.status_code == 409 and "look again" in r.json()["detail"]
        assert olga.post("/api/image-updates", json=body | {"place": seen}).status_code == 200
        step = {"name": "Stack", "action": "configure", "hosts": {"names": ["web"]},
                "modules": [{"id": "compose-app", "inputs": {"name": "more", "compose": STACK}}]}
        c.put("/api/job-defs/more", json={"id": "more", "name": "x", "stages": [{"name": "s", "steps": [step]}]})
        assert _post(olga, "cache", "8.1").status_code in (200, 403)
        assert "valkey:8.0" in str(c.main.store.get_jobdef("more").stages[0].steps[0].modules[0].inputs)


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
    assert App(**ok, images={"ghcr.io/a/b": "v1.2", "reg.example:5000/a/b": "1", "nginx": "1"}).images
    for bad in ({"a/b": "x y"}, {"a/b": "1\nprivileged: true"}, {"a/b": ""}, {"ghcr.io/a/b:1.0": "1.1"}):
        with pytest.raises(ValidationError):
            App(**ok, images=bad)


def test_what_was_taken_over_is_no_news_after_the_run(c, monkeypatch):
    """The run that brings the version updates the list of the last check, and one that changes nothing does not ask."""
    from proxer.engine import NullReporter, service
    from proxer.engine.modules import RunResult, StepResult
    from proxer.engine.ssh import Result

    vm = c.get("/api/vms/web").json()["vm"]
    vm["modules"] = [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK}}]
    assert c.put("/api/vms/web", json=vm).status_code == 200
    _report(c, "pics")
    report = c.main.store.load_updates()["web"]
    c.main.store.save_update("web", {**report, "summary": {"images_newer": 3, "images_outdated": 0}})
    status, asked = ["ok"], []

    class Guest:
        def run(self, script, timeout=0):
            asked.append(script)
            return Result(0, "server|ghcr.io/pics/server:v1.1.0\nml|ghcr.io/pics/ml:v1.1.0\ncache|1a2b3c\n", "")
    monkeypatch.setattr(c.main.engine, "guest", lambda *a, **k: Guest())
    monkeypatch.setattr(c.main.engine, "_not_now", lambda *a: (None, None))
    monkeypatch.setattr(service, "run_modules", lambda *a, **k: RunResult(
        vm="web", results=[StepResult("compose-app", "compose.yaml", status[0])]))

    def after():
        c.main.engine.configure(NullReporter(), ["web"])
        data = c.main.store.load_updates()["web"]
        return data["summary"]["images_newer"], {x["name"]: [n["tag"] for n in x["newer"]] for x in data["containers"]}
    assert after()[0] == 3 and asked == []
    status[0] = "changed"
    # the image of the last one cannot be told from what docker says: it stays as it was
    assert after() == (2, {"server": ["v2.0.0"], "ml": [], "cache": ["8.1"]})


def test_a_version_waiting_for_its_run_names_its_own_stack(c):
    vm = c.get("/api/vms/web").json()["vm"]
    vm["modules"] = [{"id": "compose-app", "inputs": {"name": "other", "compose": STACK.replace("v1.0.0", "v1.1.0")}}]
    assert c.put("/api/vms/web", json=vm).status_code == 200
    job = {"name": "Stack", "action": "configure", "hosts": {"names": ["web"]},
           "modules": [{"id": "compose-app", "inputs": {"name": "pics", "compose": STACK.replace("v1.0.0", "v1.1.0")}}]}
    r = c.put("/api/job-defs/pics", json={"id": "pics", "name": "Pics", "stages": [{"name": "s", "steps": [job]}]})
    assert r.status_code in (200, 201), r.text
    _report(c, "pics")
    assert "already saved (job)" in _post(c, preview=True).json()["detail"]
