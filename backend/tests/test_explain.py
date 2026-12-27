"""What a module does, in words (engine/explain.py)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from proxer.engine.explain import Explainer, inputs_read
from proxer.engine.modules import Module, load_module, load_modules

HUB012 = Path(__file__).parent / "hub012" / "modules"


def module(steps: list, inputs: dict | None = None, **more) -> Module:
    return Module(id="x", name="X", steps=steps, inputs=inputs or {}, **more)


def effects(mod: Module) -> list[tuple]:
    return [(e["kind"], e["name"], e["does"], e["when"]) for e in Explainer(mod).sum()]


def when(expr: str) -> str:
    mod = module([{"name": "Sources", "package": {"name": "a"}, "register": "sources"},
                  {"package": {"name": "b"}, "when": expr}],
                 {"on": {"type": "bool", "label": "Rotate logs"},
                  "url": {"type": "string", "label": "Proxy (optional)"}, "n": {"type": "int"},
                  "names": {"type": "list", "label": "Names"},
                  "pw": {"type": "secret", "label": "Password"}, "ed": {"type": "choice", "label": "Edition"}})
    return Explainer(mod).step(mod.steps[1])["when_text"]


@pytest.mark.parametrize("expr,words", [
    ("inputs.on", "“Rotate logs” is on"),
    ("not inputs.on", "“Rotate logs” is off"),
    ("inputs.on == false", "“Rotate logs” is off"),
    ("inputs.url", "“Proxy” is filled in"),
    ("inputs.url != ''", "“Proxy” is filled in"),
    ("inputs.names | length == 0", "“Names” is empty"),
    ("inputs['names'] | lines | length > 0", "“Names” is filled in"),
    ("inputs.n", "“n” is not 0"),
    ("inputs.n > 3", "“n” is above 3"),
    ("inputs.ed == 'pro'", "“Edition” is pro"),
    ("inputs.ed in ['a', 'b']", "“Edition” is one of a, b"),
    ("vm.kind != 'container'", "the machine is not a container"),
    ("facts.os_id == 'ubuntu' and inputs.on", "the system is ubuntu and “Rotate logs” is on"),
    ("not (inputs.on or inputs.pw)", "“Rotate logs” is off and “Password” is empty"),
    ("inputs.on and (inputs.url or inputs.pw)",
     "“Rotate logs” is on and (“Proxy” is filled in or “Password” is filled in)"),
    ("registered.sources is defined", "the step “Sources” changed something"),
    ("item not in inputs.names", "the entry is not in “Names”"),
])
def test_conditions_in_words(expr, words):
    assert when(expr) == words


@pytest.mark.parametrize("expr", ["inputs.url | length > 3", "(inputs.a != '') != (inputs.b != '')", "inputs.gone",
                                  "vm.cores * 2 == 4", "this is (broken"])
def test_a_condition_that_cannot_be_read_is_shown_as_written(expr):
    assert when(expr) == f"`{expr}`"


def test_names_and_what_they_depend_on():
    mod = module([
        {"package": {"name": "{{ ['git'] + (['xfsprogs'] if inputs.xfs else []) + inputs.more }}"}},
        {"file": {"dest": "/etc/{{ inputs.name | quote }}/a", "state": "{{ 'present' if inputs.xfs else 'absent' }}"}},
        {"service": {"name": "{{ item }}", "enabled": True}, "loop": ["one", "two"]},
        {"user": {"name": "{{ item }}", "groups": ["docker"]}, "loop": "{{ inputs.more or [vm.user] }}"},
        {"name": "Stop", "command": {"cmd": "echo no >&2; exit 1", "unless": "true"}},
        {"name": "Maybe", "command": {"cmd": "test -e /x || exit 1", "unless": "true"}},
    ], {"xfs": {"type": "bool", "label": "XFS"}, "more": {"type": "list", "label": "More"}, "name": {"label": "Name"}},
        handlers={"re": {"command": {"cmd": "one -t && systemctl reload one"}}})
    assert effects(mod) == [
        ("package", "git", "installed", ""), ("package", "xfsprogs", "installed", "“XFS” is on"),
        ("package", "‹More›", "installed", ""), ("file", "/etc/‹Name›/a", "written", "“XFS” is on"),
        ("service", "one", "runs, starts at boot, reloaded after a change", ""),
        ("service", "two", "runs, starts at boot", ""),
        ("user", "‹More or login user of the machine›", "in the group docker", ""),
        ("requirement", "Stop", "or the module stops", ""), ("command", "Maybe", "runs when needed", ""),
    ]
    assert Explainer(mod).sum()[3]["otherwise"] == "removed"


def test_containers_by_their_images(tmp_path):
    folder = tmp_path / "x"
    (folder / "templates").mkdir(parents=True)
    (folder / "templates/c.j2").write_text("services:\n  a:\n    image: ghcr.io/a/b:{{ inputs.version }}\n")
    (folder / "module.yaml").write_text(yaml.safe_dump({
        "id": "x", "name": "X", "inputs": {"version": {"label": "Version"}}, "steps": [
            {"template": {"src": "c.j2", "dest": "/opt/x/compose.yaml", "mode": "0600"}},
            {"command": {"cmd": "docker compose up -d", "chdir": "/opt/x", "unless": "false"}}]}))
    public = load_module(folder, "workspace").public(explain=True)
    assert [(e["kind"], e["name"]) for e in public["effects"]] == [("file", "/opt/x/compose.yaml"),
                                                                   ("container", "ghcr.io/a/b:‹Version›")]
    one = public["step_info"][0]
    assert one["inputs"] == ["version"] and "image: ghcr.io" in one["source"] and one["sensitive"]
    assert public["input_use"]["version"] == {"steps": [1], "handlers": [], "checks": [], "remove": False}


def test_a_source_outside_of_the_module_is_not_read(tmp_path):
    folder = tmp_path / "x"
    folder.mkdir()
    (tmp_path / "secret").write_text("top")
    mod = module([{"file": {"src": "../../secret", "dest": "/a"}}])
    assert Explainer(mod, folder).step(mod.steps[0])["source"] is None


def test_inputs_as_a_whole_are_all_of_them():
    assert inputs_read("{{ inputs | to_json }}", ["a", "b"]) == ["a", "b"]
    assert inputs_read({"cmd": ["{{ inputs['b'] }}", "inputs.a"]}, ["a", "b"]) == ["b"]


def test_a_broken_module_is_still_explained():
    mod = module([{"package": None}, {"nope": {}}, {"file": "text"},
                  {"service": {"name": "{{ broken", "state": "{{ x }}"}},
                  {"user": {"name": 5, "groups": None}, "loop": 3, "when": True}, {"line": {}}])
    public = mod.public(explain=True)
    assert len(public["step_info"]) == 6 and all("text" in s for s in public["step_info"])


@pytest.mark.parametrize("mod", load_modules(HUB012).values(), ids=lambda m: m.id)
def test_every_fixture_module_has_words(mod):
    public = mod.public(explain=True)
    assert public["effects"]
    for s in [*public["step_info"], *public["handlers"].values()]:
        assert s["text"].endswith(".") and s["check"].endswith(".")
        assert "{{" not in s["text"] and "{%" not in s["text"]
    assert set(public["input_use"]) == set(mod.inputs)


def one(step: dict, inputs: dict | None = None) -> dict:
    mod = module([step], inputs)
    return Explainer(mod).step(mod.steps[0])


def test_a_word_a_filter_changes_is_not_given_as_the_name():
    names = [e["name"] for e in one({"package": {"name": "{{ 'curl' | replace('curl', 'wget') }}"}})["effects"]]
    assert names == ["‹set per machine›"]
    assert one({"package": {"name": "{{ inputs.a | lower }}"}}, {"a": {"label": "A"}})["effects"][0]["name"] == "‹A›"


def test_texts_are_added_to_one_name_and_lists_to_several():
    inputs = {"v": {"label": "Version"}, "l": {"type": "list", "label": "More"}}
    assert effects(module([{"package": {"name": "{{ 'python' + '3' }}"}}])) == [("package", "python3", "installed", "")]
    assert effects(module([{"package": {"name": "{{ 'php' + inputs.v }}"}}], inputs))[0][1] == "php‹Version›"
    assert [e[1] for e in effects(module([{"package": {"name": "{{ ['a'] + inputs.l }}"}}], inputs))] == ["a", "‹More›"]


@pytest.mark.parametrize("step", [
    {"package": {"name": "{{ " + " + ".join(["['curl']"] * 3000) + " }}"}},
    {"command": {"cmd": "x {{ " + "(" * 400 + "inputs.on" + ")" * 400 + " }}", "creates": "/x"}},
    {"service": {"name": "ssh", "enabled": []}},
    {"file": {"dest": "/x/{{ item['²'] }}", "content": "a", "mode": [], "sensitive": {}}, "loop": ["a"]},
])
def test_one_odd_step_never_breaks_the_list_of_modules(step):
    mod = module([step, {"package": {"name": "git"}}], {"on": {"type": "bool"}})
    assert "git" in [e["name"] for e in mod.public()["effects"]]
    assert all(s["text"] for s in mod.public(explain=True)["step_info"])


@pytest.mark.parametrize("expr", ["inputs.url == none", "inputs.names == ''", "inputs.n == false",
                                  "inputs.url | default('x')", "inputs.url | int"])
def test_equal_is_not_the_same_as_empty(expr):
    assert when(expr) == f"`{expr}`"


@pytest.mark.parametrize("body,words", [
    ({"creates": "/m", "unless": "false"}, "Skipped when /m exists."),
    ({"unless": "test -e /m", "onlyif": "true"}, "Skipped when the check below succeeds."),
    ({"unless": "false"}, "Nothing is asked first: it runs whenever this step applies."),
])
def test_the_first_guard_counts(body, words):
    assert one({"command": {"cmd": "x", **body}})["check"] == words


@pytest.mark.parametrize("cmd,kind", [
    ('echo "no (really); see > there" \\\n  "x" >&2\nexit 1', "requirement"),
    ("printf 'no\\n' >&2 && exit 2", "requirement"),
    ("touch /marker; exit 1", "command"), ("echo x > /etc/y; exit 1", "command"), ("echo $(rm /x); exit 1", "command"),
    ("echo a | tee /b; exit 1", "command"), ("echo a & rm /b; exit 1", "command"), ("echo a; exit 0", "command"),
])
def test_only_a_message_and_an_exit_change_nothing(cmd, kind):
    assert [e["kind"] for e in one({"command": {"cmd": cmd, "unless": "x"}})["effects"]] == [kind]


def test_a_loop_over_nothing_does_nothing():
    out = one({"package": {"name": "{{ item }}"}, "loop": []})
    assert out["effects"] == [] and out["text"].startswith("Does nothing")


def test_two_conditions_are_not_the_two_sides_of_one():
    inputs = {"a": {"type": "bool", "label": "A"}, "b": {"type": "bool", "label": "B"}}
    out = one({"package": {"name": "{{ (['curl'] if inputs.a else []) + (['curl'] if inputs.b else []) }}"}}, inputs)
    assert [(e["when"], e.get("otherwise")) for e in out["effects"]] == [("“A” is on", None), ("“B” is on", None)]
    pick = one({"package": {"name": "{{ 'x' if inputs.a else 'y' }}"}}, inputs)["effects"]
    assert [e.get("either") for e in pick] == [True, True] and "switch" not in pick[0]


def test_private_only_when_it_is_for_sure():
    def private(**more) -> bool:
        return one({"file": {"dest": "/a", "content": "x", **more}}, {"p": {"type": "bool"}})["sensitive"]
    assert private(sensitive=True) and private(mode="0600") and private(sensitive="{{ inputs.p }}", mode="0400")
    assert not private(sensitive="{{ inputs.p }}", mode="0644") and not private(mode="{{ '0600' }}") and not private()
