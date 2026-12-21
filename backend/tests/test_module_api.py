"""Module create/save through the API: create-only ids, files the editor cannot edit are kept."""
import yaml
from test_api import env  # noqa: F401  (fixture)

MOD = {"id": "kit", "name": "Kit", "steps": [
    {"name": "Page", "template": {"src": "page.j2", "dest": "/tmp/page"}},
    {"name": "Logo", "file": {"src": "logo.png", "dest": "/tmp/logo.png"}},
]}


def test_create_refuses_existing_ids(env):  # noqa: F811
    c = env
    spec = {"id": "docker", "name": "My docker", "steps": []}
    r = c.put("/api/modules/docker", params={"create": "true"}, json={"spec": spec})
    assert r.status_code == 409 and "already exists" in r.json()["detail"]
    assert c.get("/api/modules/docker").json()["name"] == "Docker"
    ok = {"id": "mine", "name": "Mine", "steps": []}
    assert c.put("/api/modules/mine", params={"create": "true"}, json={"spec": ok}).status_code == 200
    assert c.put("/api/modules/mine", params={"create": "true"}, json={"spec": ok}).status_code == 409
    assert c.put("/api/modules/mine", json={"spec": {**ok, "description": "edited"}}).status_code == 200


def test_save_keeps_binary_and_large_files(env):  # noqa: F811
    c = env
    folder = c.ws / "modules" / "kit"
    (folder / "templates").mkdir(parents=True)
    (folder / "files").mkdir()
    (folder / "templates" / "page.j2").write_text("hello\n")
    (folder / "files" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff\xfe")
    (folder / "files" / "big.txt").write_text("x" * (300 * 1024))
    (folder / "module.yaml").write_text(yaml.safe_dump(MOD))
    one = c.get("/api/modules/kit").json()
    assert one["errors"] == []
    assert set(one["kept_files"]) == {"files/logo.png", "files/big.txt"}
    assert "logo.png" not in one["static_files"]
    # The editor sends what it shows: the template, and files without the binary and the large one.
    body = {"spec": {**one["spec"], "description": "changed"}, "templates": one["templates"],
            "files": one["static_files"]}
    v = c.post("/api/modules/validate", json=body).json()
    assert v["ok"], v["errors"]
    assert c.put("/api/modules/kit", json=body).status_code == 200
    assert (folder / "files" / "logo.png").read_bytes().startswith(b"\x89PNG")
    assert (folder / "files" / "big.txt").stat().st_size == 300 * 1024
    # A text file the editor removed is removed.
    body["templates"] = {"page.j2": "hello\n", "extra.j2": "x"}
    assert c.put("/api/modules/kit", json=body).status_code == 200
    body["templates"] = {"page.j2": "hello\n"}
    assert c.put("/api/modules/kit", json=body).status_code == 200
    assert not (folder / "templates" / "extra.j2").exists()
