"""The route of the owner for the strategies written as code (SPEC-031 A2, 7): the token and the confirmation of the owner's tab are needed to approve, and the reviewer comes first."""
from code_support import BRIEF, CODER, REVIEWER, RESEARCHER, make_bank, put_files
from e2e_h4.support import caller, ok
from permissions_support import HEADERS, owner  # noqa: F401  (fixture)

from hokma.rpc.ws import SESSION_TOKEN


def draft(slug="inside_bar"):
    bank_id = make_bank(None, f"Strategy {slug}")
    made = ok("strategy_brief_write", {"bank_id": bank_id, "slug": slug, "title": slug, "brief": BRIEF}, caller(RESEARCHER))
    put_files(slug)
    return ok("strategy_code_save", {"rule_id": made["rule_id"], "default_symbol": "MNQ", "default_contracts": 1}, caller(CODER))


def approve_by_reviewer(kept):
    return ok("strategy_code_verdict", {"rule_version_id": kept["rule_version_id"], "verdict": "approved"}, caller(REVIEWER))


def test_the_routes_need_the_token_and_the_owner_no_longer_approves_or_rejects(owner):
    kept = draft()
    path = f"/api/strategy-code/{kept['rule_version_id']}"
    for url in ("/api/strategy-code", path):
        assert owner.client.get(url).status_code == 401, url
    only_token = {"X-Hokma-Token": SESSION_TOKEN}
    assert owner.client.get(path, headers=only_token).status_code == 200            # reading needs only the token
    for tail in ("/approve", "/reject"):                                              # 1.5.0: there is no approval of the owner
        res = owner.client.post(path + tail, json={"confirm": True}, headers=HEADERS)
        assert res.status_code in (404, 405), tail
    assert owner.client.get(path, headers=only_token).json()["stage"] == "draft"


def test_the_rows_of_the_optimizer_are_the_versions_the_reviewer_approved_and_nothing_else_changes_them(owner):
    kept = draft()
    assert owner.client.get("/api/strategy-code?stage=generated", headers=HEADERS).json()["rows"] == []
    approve_by_reviewer(kept)
    [row] = owner.client.get("/api/strategy-code?stage=generated", headers=HEADERS).json()["rows"]
    assert (row["registry_id"], row["stage"], row["origin"], row["tests"], row["reviewer"]) == ("u_str001_v1", "generated", {"kind": "hokma"}, 4, REVIEWER)
    assert "inside bar" in row["summary"]
    detail = owner.client.get(f"/api/strategy-code/{kept['rule_version_id']}", headers=HEADERS).json()
    assert "class InsideBarBreakout" in detail["code"] and detail["agent_reviewed"] is True and detail["owner_reviewed"] is False
    from hokma.factory import user_rules

    user_rules.propose_gate(kept["registry_id"])                                     # a generated version can be proposed: no approval of the owner is asked
    assert not hasattr(user_rules, "owner_decision")
