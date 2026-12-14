"""The kit and the catalog no longer carry the old rule that agents never fire an entry (task 3783, bug 1338).

The agents of a desk place entries and manage positions with the order tools; only the hard limits stop an order.
A text that says again that entries come only from bots or from proposals the owner approves would make the model refuse
before it calls the tool.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "kit" / "template"
CATALOGS = [ROOT / "backend" / "hokma" / "catalog" / "en.json", ROOT / "backend" / "hokma" / "catalog" / "es.json"]
DESK_SERVICE = ROOT / "backend" / "hokma" / "desks" / "service.py"

OLD_RULES = [
    r"no agent fires an entry",
    r"never fires an entry",
    r"fires? an entry on its own",
    r"entries come from (the desk's )?bots or from proposals",
    r"from proposals (the )?(owner|\{\{owner_name\}\}) approves",
    r"an agent never sends an order on its own",
    r"proposes entries with a reason for a desk; sends no orders",
    r"proposes only: it never sends orders",
    r"send or prepare orders: it proposes",
    r"ning[\xfa\u00fa]n agente dispara",
    r"las entradas salen de bots",
    r"propuestas que (tu|el due[\xf1]o) aprueba",
    r"el desk tampoco env[\xed\u00ed]a [\xf3\u00f3]rdenes",
]


def texts():
    for path in sorted(TEMPLATE.rglob("*.md")):
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")
    for path in CATALOGS:
        yield path.relative_to(ROOT).as_posix(), "\n".join(str(v) for v in json.loads(path.read_text(encoding="utf-8")).values())
    yield DESK_SERVICE.relative_to(ROOT).as_posix(), DESK_SERVICE.read_text(encoding="utf-8")


def test_the_old_rule_that_agents_never_fire_an_entry_is_gone():
    found = [(name, rule) for name, text in texts() for rule in OLD_RULES if re.search(rule, text, re.I)]
    assert not found, found


def test_the_main_manual_states_the_new_rule():
    manual = (TEMPLATE / "HOKMA.md").read_text(encoding="utf-8")
    assert "straight to the broker with no approval from {{owner_name}}" in manual
    for tool in ("order_place", "order_replace", "order_cancel"):
        assert tool in manual


def test_the_main_agent_sends_the_orders_the_owner_asks_for_in_the_chat():
    agent = (TEMPLATE / "agents" / "hokma.md").read_text(encoding="utf-8")
    for tool in ("account_order_place", "account_order_cancel", "account_order_replace", "account_position_close"):
        assert tool in agent
