"""The MCP server at /api/mcp: JSON-RPC, tools filtered by scope, tool calls checked like REST calls."""
from test_api import WEB, env  # noqa: F401 - the fixture is used by name


def rpc(c, h, method, params=None, mid=1):
    r = c.post("/api/mcp", headers=h, json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
    assert r.status_code == 200, r.text
    return r.json()


def call(c, h, tool, **args):
    return rpc(c, h, "tools/call", {"name": tool, "arguments": args})["result"]


def token(c, name, scope):
    r = c.post("/api/tokens", json={"name": name, "scope": scope, "approve_deletes": False})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_mcp_handshake_and_tools(env):  # noqa: F811
    c = env
    h = token(c, "agent", "write")
    init = rpc(c, h, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "1"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["serverInfo"]["name"] == "proxer"
    assert "tools" in init["capabilities"]
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert c.post("/api/mcp", headers=h, json=note).status_code == 202
    names = {t["name"] for t in rpc(c, h, "tools/list")["result"]["tools"]}
    assert {"list_vms", "save_vm", "start_job", "rollout_preview", "list_secrets"} <= names
    assert rpc(c, h, "nope")["error"]["code"] == -32601

    res = call(c, h, "save_vm", vm=WEB)
    assert not res["isError"], res
    assert "web01" in call(c, h, "list_vms")["content"][0]["text"]
    prev = call(c, h, "rollout_preview", vm="web01")["structuredContent"]
    assert prev["proxmox"]["summary"].get("create") == 1
    job = call(c, h, "start_job", action="plan")["structuredContent"]
    got = call(c, h, "get_job", id=job["id"], tail=5)
    assert not got["isError"] and "log" in got["structuredContent"]
    bad = call(c, h, "get_vm", name="missing")
    assert bad["isError"] and "404" in bad["content"][0]["text"]
    assert call(c, h, "get_vm", nope=1)["isError"]
    # the token's actor is recorded as for the REST API
    assert "token:agent" in str(c.get("/api/jobs").json()[0].get("actor"))


def test_mcp_respects_scopes(env):  # noqa: F811
    c = env
    ro = token(c, "reader", "read")
    names = {t["name"] for t in rpc(c, ro, "tools/list")["result"]["tools"]}
    assert "list_vms" in names and "save_vm" not in names and "start_job" not in names
    assert {"list_secrets", "get_secret", "reveal_secret", "generate_secret"} <= names
    assert "list_secret_approvals" in names
    assert not {"put_secret", "delete_secret", "approve_secret_use", "revoke_secret_approval"} & names
    res = call(c, ro, "put_secret", name="x", value="yyyyyy")
    assert res["isError"] and "has scope 'read'" in res["content"][0]["text"]
    # calling a hidden tool anyway is refused by the REST layer
    res = call(c, ro, "save_vm", vm=WEB)
    assert res["isError"] and "403" in res["content"][0]["text"]
    assert c.get("/api/vms/web01").status_code == 404

    sec = token(c, "claude", "secrets")
    c.post("/api/secret-envs", json={"id": "agents", "name": "AI agents", "color": "purple",
                                     "access": [{"subject": "token:claude", "level": "write"}]})
    c.post("/api/secrets", json={"name": "admin/root", "kind": "password", "value": "only-for-admins"})
    names = {t["name"] for t in rpc(c, sec, "tools/list")["result"]["tools"]}
    assert names >= {"list_secrets", "reveal_secret", "put_secret", "whoami"} and "list_vms" not in names
    assert call(c, sec, "list_vms")["isError"]
    assert not call(c, sec, "put_secret", name="agents/key", env="agents", generate=True, kind="token")["isError"]
    assert call(c, sec, "reveal_secret", name="agents/key")["structuredContent"]["value"]
    assert call(c, sec, "reveal_secret", name="admin/root")["isError"]


def test_mcp_needs_auth_and_valid_json(env):  # noqa: F811
    c = env
    c.cookies.clear()
    assert c.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401
    h = {"Authorization": "Bearer nope"}
    assert c.post("/api/mcp", headers=h, json={}).status_code == 401
    c.post("/api/auth/login", json={"password": "correct horse"})
    ro = token(c, "reader", "read")
    assert c.post("/api/mcp", headers=ro, content=b"{").json()["error"]["code"] == -32700
    assert c.get("/api/mcp", headers=ro).status_code == 405
    batch = c.post("/api/mcp", headers=ro, json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                                 {"jsonrpc": "2.0", "method": "notifications/initialized"}]).json()
    assert batch == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


# --- coverage: every route is a tool or has a reason not to be one ---------------------------------
def _route_of(app, method, path):
    """The route FastAPI would call, as "METHOD /api/path/{param}"."""
    from fastapi.routing import APIRoute
    for r in app.routes:
        if isinstance(r, APIRoute) and method in r.methods and r.path_regex.match(path):
            return f"{method} {r.path}"
    return None


def test_mcp_covers_every_route(env):  # noqa: F811
    from fastapi.routing import APIRoute

    from proxer import main, mcp
    routes = {f"{m} {r.path}" for r in main.app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")
              for m in r.methods - {"HEAD", "OPTIONS"}}
    reached = set()
    for t in mcp.TOOLS:
        if t.local:
            continue
        for method, sample in [(t.method, t.sample), *t.also]:
            hit = _route_of(main.app, method, sample)
            assert hit, f"{t.name}: no route for {method} {sample}"
            reached.add(hit)
    assert not (gone := set(mcp.NOT_TOOLS) - routes), f"NOT_TOOLS names routes that do not exist: {gone}"
    assert not (both := set(mcp.NOT_TOOLS) & reached), f"a tool and NOT_TOOLS: {both}"
    missing = sorted(routes - reached - set(mcp.NOT_TOOLS))
    assert not missing, ("routes without an MCP tool: add a tool to proxer/mcp.py (and a step to mcp_guide.py), or "
                         f"list the route in NOT_TOOLS with the reason: {missing}")
    # what stays with a person never becomes a tool by accident
    for t in mcp.TOOLS:
        assert not t.sample.startswith(("/api/users", "/api/tokens", "/api/machine-groups", "/api/oidc")), t.name


def test_mcp_tools_are_described(env):  # noqa: F811
    import re
    from pathlib import Path

    from proxer import mcp, mcp_guide
    names = [t.name for t in mcp.TOOLS]
    assert len(names) == len(set(names))
    guide = Path(__file__).parents[2] / "docs" / "user-guide.md"
    text = guide.read_text()
    for t in mcp.TOOLS:
        assert len(t.description) >= 20, t.name
        assert f"`{t.name}`" in text, f"docs/user-guide.md does not list the tool {t.name}"
        if not t.read_only:
            assert t.method != "GET" or t.local, t.name
        for key, prop in t.props.items():
            assert prop.get("type") or prop.get("description"), f"{t.name}.{key}"
        assert set(t.required) <= set(t.props), t.name
    # every tool a guide text names exists, and the texts stay within one tool result
    known = set(names)
    for topic in mcp_guide.TOPICS:
        body = mcp_guide.text(topic, mcp.NOT_TOOLS)
        assert 200 < len(body) < mcp.MAX_TEXT, topic
        if topic == "files":
            continue
        for word in set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", body)):
            call = re.search(rf"\b{word}\(", body) or word.startswith(("list_", "get_", "save_", "hub_", "delete_",
                                                                         "adopt_", "import_", "preview_"))
            if call and word not in ("get_job_wait", "list_", "get_", "save_", "delete_", "adopt_"):
                assert word in known or word in ("health_timeout", "allow_destroy", "allow_replace", "destroy_vmids",
                                                 "replace_vms", "dns_names", "proxy_hosts", "guest_drift"), \
                    f"guide('{topic}') names {word}, which is not a tool"
    assert set(mcp.ACTIONS) == set(__import__("typing").get_args(__import__("proxer.jobs").jobs.Action))


def test_mcp_guide_topics_are_announced_and_linked():
    from proxer import mcp, mcp_guide
    topics = [t for t in mcp_guide.TOPICS if t != "start"]
    start = mcp_guide.text("start", mcp.NOT_TOOLS).split("More: guide(topic) with")[1]
    listed = mcp.INSTRUCTIONS.split("kind of work (")[1].split(")")[0]
    for topic in topics:
        assert topic in [x.strip(" .\n") for x in start.replace("\n", " ").split(",")], f"guide(): no word of {topic}"
        assert topic in [x.strip() for x in listed.split(",")], f"the instructions do not name {topic}"
    # the way into the hub: found from where a module or a set is written, and it starts with a search
    for topic in ("software", "apps"):
        assert "guide('contribute')" in mcp_guide.text(topic, mcp.NOT_TOOLS), topic
    for topic in ("software", "apps", "images"):
        assert "hub_search(" in mcp_guide.text(topic, mcp.NOT_TOOLS), topic
    body = mcp_guide.text("contribute", mcp.NOT_TOOLS)
    for word in ("hub_search(q)", "validate_module", "save_module", "start_job('check', name)", "get_service_checks",
                 "module-remove", "min_proxer", "AGENTS.md", "tools/hub.py", "share_app_set", "submit_app_set",
                 "no tool that submits a module"):
        assert word in body, word
    assert body.count("start_job('configure', name)") == 3  # the second shows that nothing changes, the third
    # that it comes back after a removal; and a change-over to the hub's copy loses no machine's inputs
    assert body.index("hub_preview(id)") < body.index("get_usage('module', id)") < body.index("delete_module(id)") \
        < body.index("hub_install(id)") < body.index("Put the entries back")


def test_mcp_guide_actions_and_resources(env):  # noqa: F811
    c = env
    h = token(c, "agent", "write")
    start = call(c, h, "guide")["content"][0]["text"]
    assert "rollout_preview" in start and "guide(topic)" in start
    assert "vms/<name>.yaml" in call(c, h, "guide", topic="files")["content"][0]["text"]
    limits = call(c, h, "guide", topic="limits")["content"][0]["text"]
    assert "POST /api/tokens" in limits and "cannot give itself rights" in limits
    acts = call(c, h, "list_actions", action="upgrade")["structuredContent"]["actions"]
    assert [a["action"] for a in acts] == ["upgrade"] and "pilot" in acts[0]["options"]["properties"]
    assert len(call(c, h, "list_actions")["structuredContent"]["actions"]) == 30
    init = rpc(c, h, "initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert "resources" in init["capabilities"] and "guide()" in init["instructions"]
    uris = [r["uri"] for r in rpc(c, h, "resources/list")["result"]["resources"]]
    assert "proxer://guide/start" in uris
    read = rpc(c, h, "resources/read", {"uri": "proxer://guide/safety"})["result"]["contents"][0]
    assert "Ask the user before" in read["text"]
    assert rpc(c, h, "resources/read", {"uri": "proxer://guide/nope"})["error"]["code"] == -32002
    spec = next(t for t in rpc(c, h, "tools/list")["result"]["tools"] if t["name"] == "delete_vm")
    assert spec["title"] == "Delete vm" and spec["annotations"]["destructiveHint"]


def test_mcp_create_preview_and_wait(env):  # noqa: F811
    c = env
    h = token(c, "agent", "write")
    assert not call(c, h, "preview_vm", vm=WEB)["isError"]
    assert not call(c, h, "save_vm", vm=WEB, create=True)["isError"]
    again = call(c, h, "save_vm", vm=WEB, create=True)
    assert again["isError"] and "409" in again["content"][0]["text"]
    assert not call(c, h, "save_vm", vm=WEB)["isError"]  # without create it replaces
    assert rpc(c, h, "tools/call", {"name": "save_vm", "arguments": {"vm": "web01"}})["error"]["code"] == -32602
    assert "changes" in call(c, h, "plan_vm", vm=WEB)["structuredContent"]
    assert "vms/web01.yaml" in call(c, h, "list_files")["content"][0]["text"]
    assert "web01" in call(c, h, "read_file", path="vms/web01.yaml")["structuredContent"]["content"]
    assert call(c, h, "read_file", path=".proxer/vault.enc")["isError"]
    assert not call(c, h, "get_baseline")["isError"] and not call(c, h, "get_settings")["isError"]
    assert not call(c, h, "list_schedules")["isError"] and not call(c, h, "get_variables")["isError"]
    assert call(c, h, "cron_preview", cron="0 3 * * *")["structuredContent"]["error"] is None
    assert not call(c, h, "preview_hosts", names=["web01"])["isError"]
    assert not call(c, h, "get_usage", kind="machine", id="web01")["isError"]
    job = call(c, h, "start_job", action="plan")["structuredContent"]
    done = call(c, h, "get_job", id=job["id"], wait=20)["structuredContent"]
    assert done["status"] in ("succeeded", "failed")
    assert not call(c, h, "rerun_job", id=job["id"])["isError"]
    # a job definition, start to end
    jd = {"id": "nightly", "name": "Nightly", "stages": [{"name": "plan", "steps": [
        {"name": "plan", "action": "plan", "hosts": {"all": True}}]}]}
    assert not call(c, h, "save_job_def", job=jd)["isError"]
    assert call(c, h, "get_job_def", id="nightly")["structuredContent"]
    assert not call(c, h, "delete_job_def", id="nightly")["isError"]


def test_mcp_modules_and_hosts(env):  # noqa: F811
    c = env
    h = token(c, "agent", "write")
    assert "command" in call(c, h, "list_step_types")["content"][0]["text"]
    spec = {"id": "mcp-test", "name": "MOTD", "steps": [
        {"name": "motd", "file": {"dest": "/etc/motd", "content": "hello\n"}}]}
    lint = call(c, h, "validate_module", spec=spec)
    assert not lint["isError"] and not lint["structuredContent"]["errors"], lint
    assert not call(c, h, "save_module", id="mcp-test", spec=spec, create=True)["isError"]
    assert "409" in call(c, h, "save_module", id="mcp-test", spec=spec, create=True)["content"][0]["text"]
    assert not call(c, h, "delete_module", id="mcp-test")["isError"]
    listed = call(c, h, "list_modules")["content"][0]["text"]
    assert "cut at" not in listed and '"docker"' in listed and "step_info" not in listed
    # the module example of the guide is a valid module
    from proxer import mcp_guide
    t = mcp_guide.SOFTWARE
    example = "\n".join(line[5:] for line in t[t.index("     id: motd"):t.index("2. validate")].splitlines())
    assert call(c, h, "validate_module", yaml=example)["structuredContent"]["ok"]
    host = {"name": "pi", "address": "192.0.2.10"}
    assert not call(c, h, "preview_host", host=host)["isError"]
    assert not call(c, h, "save_host", host=host, create=True)["isError"]
    assert "409" in call(c, h, "save_host", host=host, create=True)["content"][0]["text"]
    boot = call(c, h, "get_host_bootstrap", name="pi")
    assert not boot["isError"] and any(n.endswith("bootstrap.sh") for n in boot["structuredContent"]["files"])
    assert "confirm" in call(c, h, "forget_host_key", name="pi", confirm=False)["content"][0]["text"]
    assert not call(c, h, "get_host", name="pi")["isError"]
    assert not call(c, h, "delete_host", name="pi")["isError"]


def test_mcp_admin_tools_need_an_admin_token(env):  # noqa: F811
    c = env
    admin_only = {"save_settings", "get_logs", "list_notification_events", "test_git_remote", "sync_git_remote",
                  "new_git_remote_key", "forget_git_remote_host_keys", "manage_imported_vm"}
    w = token(c, "writer", "write")
    seen = {t["name"] for t in rpc(c, w, "tools/list")["result"]["tools"]}
    assert not admin_only & seen and "get_settings" in seen and "get_git_remote" in seen
    settings = call(c, w, "get_settings")["structuredContent"]
    refused = call(c, w, "save_settings", settings=settings)
    assert refused["isError"] and "403" in refused["content"][0]["text"]
    assert call(c, w, "get_logs")["isError"]
    a = token(c, "boss", "admin")
    assert admin_only <= {t["name"] for t in rpc(c, a, "tools/list")["result"]["tools"]}
    assert not call(c, a, "save_settings", settings=settings)["isError"]
    assert "lines" in call(c, a, "get_logs", limit=5)["structuredContent"]
    assert "confirm" in call(c, a, "new_git_remote_key", confirm=False)["content"][0]["text"]
    ro = token(c, "reader", "read")
    seen = {t["name"] for t in rpc(c, ro, "tools/list")["result"]["tools"]}
    assert {"guide", "list_actions", "doctor", "read_file", "preview_vm", "plan_vm"} <= seen
    assert not {"save_module", "save_job_def", "validate_module", "start_job", "analyze_host"} & seen
