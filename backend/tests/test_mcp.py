"""The MCP server at /api/mcp: JSON-RPC, tools filtered by scope, tool calls checked like REST calls."""
from test_api import WEB, env  # noqa: F401 - the fixture is used by name


def rpc(c, h, method, params=None, mid=1):
    r = c.post("/api/mcp", headers=h, json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
    assert r.status_code == 200, r.text
    return r.json()


def call(c, h, tool, **args):
    return rpc(c, h, "tools/call", {"name": tool, "arguments": args})["result"]


def token(c, name, scope):
    return {"Authorization": f"Bearer {c.post('/api/tokens', json={'name': name, 'scope': scope}).json()['token']}"}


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
