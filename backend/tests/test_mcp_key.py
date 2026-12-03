"""Personal key for a remote MCP server (SPEC-0135 S6: Gamma's MCP). The key is checked with the server, kept only in
the system credential store and delivered to Claude Code through the same headersHelper as an OAuth token.

Uses the fake server of test_mcp_auth.py: it accepts any token listed in `fake.access`.
"""
import json
import logging

from fastapi.testclient import TestClient  # noqa: F401  (client fixture)

from dbsupport import db, env  # noqa: F401  (fixtures)
from hokma.kit import engine_key, launch
from hokma.status import mcp_auth, mcp_oauth
from test_mcp_auth import HEADERS, FakeAuth, client, everything_on_disk, fake, store  # noqa: F401  (fixtures and helpers)

KEY = "gc_mcp_" + "Zx9Qa-bC_dEfGhIjKlMnOpQrStUvWxYz0123456789"      # 7 + 43 characters, like the real ones


def add_with_key(client, fake, key=KEY, name="gamma"):
    return client.post("/api/extensions/servers", json={"name": name, "url": fake.base + "/mcp", "key": key},
                       headers=HEADERS)


def test_add_with_key_is_connected_and_the_key_stays_in_the_store(client, fake, store, env, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    fake.access.add(KEY)
    r = add_with_key(client, fake)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["state"] == "connected" and body["key_hint"] == KEY[:12] + "…"
    assert store.get_password("hokma-engine-mcp", "gamma:access") == KEY

    listed = client.get("/api/extensions/servers", headers=HEADERS)
    seen = everything_on_disk(env) + caplog.text + r.text + listed.text
    assert KEY not in seen and KEY[12:] not in seen                       # not on disk, in logs or in a response
    assert listed.json()["servers"][0]["key_hint"] == KEY[:12] + "…"


def test_claude_gets_the_key_through_the_headers_helper_not_in_the_config_file(client, fake, capsys, env):  # noqa: F811
    fake.access.add(KEY)
    assert add_with_key(client, fake).status_code == 201
    path = launch.write_mcp_config()
    text = open(path, encoding="utf-8").read()
    entry = json.loads(text)["mcpServers"]["gamma"]
    assert entry["type"] == "http" and "--mcp gamma" in entry["headersHelper"]
    assert KEY not in text and KEY[7:] not in text
    assert engine_key.main(["--mcp", "gamma"]) == 0
    assert json.loads(capsys.readouterr().out) == {"Authorization": f"Bearer {KEY}"}
    assert mcp_oauth.access_token("gamma") == KEY                          # the other engines read it the same way


def test_a_key_the_server_refuses_saves_nothing(client, fake, store):  # noqa: F811
    r = add_with_key(client, fake)                                        # the fake does not know KEY
    assert r.status_code == 400 and "HTTP 401" in r.json()["detail"] and KEY not in r.text
    assert client.get("/api/extensions/servers", headers=HEADERS).json()["servers"] == []
    assert store.store == {}


def test_a_key_with_a_bad_format_is_refused_before_asking_the_server(client, fake, store):  # noqa: F811
    for bad in ("short", "has space in it 1234567890", "x" * 600):
        r = add_with_key(client, fake, key=bad)
        assert r.status_code in (400, 422), r.text
    assert store.store == {}


def test_set_key_on_an_existing_server_and_a_wrong_replacement_keeps_the_old_one(client, fake, store):  # noqa: F811
    r = client.post("/api/extensions/servers", json={"name": "gamma", "url": fake.base + "/mcp"}, headers=HEADERS)
    assert r.status_code == 201 and r.json()["state"] == "needs_auth" and "key_hint" not in r.json()

    fake.access.add(KEY)
    r = client.put("/api/connections/mcp-servers/gamma/key", json={"key": KEY}, headers=HEADERS)
    assert r.status_code == 200 and r.json()["state"] == "connected" and r.json()["key_hint"] == KEY[:12] + "…"

    other = "gc_mcp_" + "A" * 43
    r = client.put("/api/connections/mcp-servers/gamma/key", json={"key": other}, headers=HEADERS)
    assert r.status_code == 400 and other not in r.text
    assert store.get_password("hokma-engine-mcp", "gamma:access") == KEY


def test_set_key_for_an_unknown_server_is_404(client, fake):  # noqa: F811
    assert client.put("/api/connections/mcp-servers/nope/key", json={"key": KEY}, headers=HEADERS).status_code == 404


def test_revoke_forgets_the_key_and_the_hint(client, fake, store):  # noqa: F811
    fake.access.add(KEY)
    assert add_with_key(client, fake).status_code == 201
    r = client.post("/api/extensions/servers/gamma/logout", headers=HEADERS)
    assert r.status_code == 200 and "key_hint" not in r.json() and r.json()["state"] == "needs_auth"
    assert store.get_password("hokma-engine-mcp", "gamma:access") is None
    assert "key_hint" not in mcp_oauth.load_state().get("gamma", {})


def test_removing_the_server_removes_the_key(client, fake, store):  # noqa: F811
    fake.access.add(KEY)
    assert add_with_key(client, fake).status_code == 201
    assert client.delete("/api/extensions/servers/gamma", headers=HEADERS).status_code == 200
    assert store.get_password("hokma-engine-mcp", "gamma:access") is None


def test_without_a_credential_store_the_key_is_not_kept_anywhere_else(client, fake, monkeypatch, env):  # noqa: F811
    fake.access.add(KEY)
    monkeypatch.setattr(mcp_auth, "_store_ready", lambda: False)
    r = add_with_key(client, fake)
    assert r.status_code == 409 and KEY not in r.text
    assert KEY not in everything_on_disk(env)


def test_key_hint_never_reveals_a_short_key(client):  # noqa: F811
    assert mcp_auth.key_hint("a" * 16) == "aaaa…"
    assert mcp_auth.key_hint(KEY) == KEY[:12] + "…"
