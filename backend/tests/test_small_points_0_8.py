"""Milestone 0.8, small points: the default image as a setting (schedules.yaml: see test_pipelines.py)."""
import yaml
from test_api import env, git  # noqa: F401 - pytest fixture

from proxer.models import VM, Settings
from proxer.store import Store


def test_default_image_setting_is_validated(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    assert s["default_image"] == "ubuntu-24.04"
    assert "default_image: ubuntu-24.04" in (c.ws / "proxer.yaml").read_text()
    assert "default_image" in c.get("/api/schema/settings").json()["properties"]
    r = c.put("/api/settings", json={**s, "default_image": "nope"})
    assert r.status_code == 422 and "unknown image 'nope'" in r.json()["detail"]
    assert c.get("/api/settings").json()["default_image"] == "ubuntu-24.04"  # nothing was saved
    assert c.put("/api/settings", json={**s, "default_image": " debian-12 "}).json()["default_image"] == "debian-12"
    # a static template counts, as long as it is in the same settings
    tpl = {"templates": {"old-tpl": {"label": "Old", "vmid": 9100}}}
    assert c.put("/api/settings", json={**s, **tpl, "default_image": "old-tpl"}).status_code == 200
    assert c.put("/api/settings", json={**s, "templates": {}, "default_image": "old-tpl"}).status_code == 422
    assert c.put("/api/settings", json={**s, "default_image": ""}).json()["default_image"] == ""  # none


def test_vm_without_image_gets_the_default(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    assert c.put("/api/settings", json={**s, "default_image": "debian-12"}).status_code == 200
    # API: a spec without image takes the default, and it is written into the file
    r = c.post("/api/vms", json={"name": "web01"})
    assert r.status_code == 201 and r.json()["vm"]["image"] == "debian-12"
    assert yaml.safe_load((c.ws / "vms" / "web01.yaml").read_text())["image"] == "debian-12"
    assert c.put("/api/vms/web02", json={"name": "web02", "image": ""}).json()["vm"]["image"] == "debian-12"
    assert "image: debian-12" in c.post("/api/preview", json={"name": "web03"}).json()["vms/web03.yaml"]
    # an explicit image stays, also the old hard-coded one
    assert c.post("/api/vms", json={"name": "web04", "image": "ubuntu-24.04"}).json()["vm"]["image"] == "ubuntu-24.04"
    # a hand-written file without image follows the setting when it is read
    (c.ws / "vms" / "hand.yaml").write_text("name: hand\ncores: 1\n")
    assert c.get("/api/vms/hand").json()["vm"]["image"] == "debian-12"
    assert c.put("/api/settings", json={**s, "default_image": "debian-13"}).status_code == 200
    assert c.get("/api/vms/hand").json()["vm"]["image"] == "debian-13"
    assert c.get("/api/vms/web01").json()["vm"]["image"] == "debian-12"
    # without a default image such a file does not load and a request needs its own image
    assert c.put("/api/settings", json={**s, "default_image": ""}).status_code == 200
    r = c.get("/api/vms/hand")
    assert r.status_code == 422 and "no default image is set" in r.json()["detail"]
    r = c.post("/api/vms", json={"name": "web05"})
    assert r.status_code == 422 and "no default image is set" in r.json()["detail"]
    assert c.post("/api/vms", json={"name": "web05", "image": "debian-12"}).status_code == 201


def test_default_image_cannot_be_deleted(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    r = c.delete("/api/images/ubuntu-24.04")
    assert r.status_code == 409 and "default image for new machines" in r.json()["detail"]
    assert (c.ws / "images" / "ubuntu-24.04.yaml").exists()
    assert c.put("/api/settings", json={**s, "default_image": "debian-12"}).status_code == 200
    assert c.delete("/api/images/ubuntu-24.04").json()["ok"]
    assert c.delete("/api/images/debian-12").status_code == 409
    assert c.delete("/api/images/nope").status_code == 404


def test_old_workspace_keeps_the_image_of_files_without_one(tmp_path):
    st = Store(tmp_path / "ws")
    st.init()
    # a 0.7 workspace: proxer.yaml without default_image, VM files with and without an image
    raw = yaml.safe_load((st.root / "proxer.yaml").read_text())
    raw.pop("default_image")
    (st.root / "proxer.yaml").write_text(yaml.safe_dump(raw))
    (st.vms_dir / "plain.yaml").write_text("# by hand\nname: plain\ncores: 4\n")
    (st.vms_dir / "deb.yaml").write_text("name: deb\nimage: debian-12\n")
    (st.vms_dir / "legacy.yaml").write_text("name: legacy\ntemplate: debian-13\n")
    (st.vms_dir / "broken.yaml").write_text("name: [\n")
    st.commit("0.7 workspace")

    st = Store(tmp_path / "ws")
    st.init()
    assert st.load_settings().default_image == "ubuntu-24.04"
    plain = yaml.safe_load((st.vms_dir / "plain.yaml").read_text())
    assert plain == {"name": "plain", "cores": 4, "image": "ubuntu-24.04"}  # only the image was added
    assert (st.vms_dir / "broken.yaml").read_text() == "name: [\n"
    assert "image" not in yaml.safe_load((st.vms_dir / "legacy.yaml").read_text())
    assert not git(st.root, "status", "--porcelain").strip()
    assert st.history(1)[0]["subject"] == "proxer: default image as a setting (image written into plain)"
    # so the machines keep their image when the default changes
    s = st.load_settings()
    s.default_image = "debian-13"
    st.save_settings(s)
    assert {v.name: v.image for v in st.list_vms()} == {"plain": "ubuntu-24.04", "deb": "debian-12",
                                                         "legacy": "debian-13"}
    # the migration runs once: a file written later without an image follows the setting
    (st.vms_dir / "later.yaml").write_text("name: later\n")
    assert Store(tmp_path / "ws").migrate_default_image() == []
    st.init()
    assert st.get_vm("later").image == "debian-13" and "image" not in (st.vms_dir / "later.yaml").read_text()
    st.set_vmid("later", 123)  # the first apply writes the file back: with the image it was created from
    assert yaml.safe_load((st.vms_dir / "later.yaml").read_text())["image"] == "debian-13"


def test_old_workspace_without_ubuntu_gets_no_default(tmp_path):
    st = Store(tmp_path / "ws")
    st.init()
    raw = yaml.safe_load((st.root / "proxer.yaml").read_text())
    raw.pop("default_image")
    (st.root / "proxer.yaml").write_text(yaml.safe_dump(raw))
    st.delete_image("ubuntu-24.04")
    st.commit("0.7 workspace without the ubuntu-24.04 image")
    st.init()
    assert st.load_settings().default_image == ""
    assert (st.root / "images" / "debian-12.yaml").exists() and not (st.root / "images" / "ubuntu-24.04.yaml").exists()


def test_models():
    assert Settings().default_image == "ubuntu-24.04" and Settings(default_image=None).default_image == ""
    assert VM(name="a").uses_default_image and VM(name="a", image="").uses_default_image
    assert not VM(name="a", image="debian-12").uses_default_image
    assert not VM(name="a", template="debian-12").uses_default_image  # the Terraform-era key
