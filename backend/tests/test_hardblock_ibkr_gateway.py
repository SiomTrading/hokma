"""The lock of real money also covers IB Gateway and its libraries (SPEC-042 P10): an agent cannot open a socket to the IB Gateway or TWS API port (4001, 4002,
7496, 7497) and cannot import a library that talks to Interactive Brokers (ib_async, ib_insync, ibapi). The agents operate IBKR only through the order tools of Hokma."""
import json

import pytest
from hardblock_support import box  # noqa: F401  (fixture)

from hokma.kit import hardblock
from hokma.permissions.broker import BrokerCtx, check


@pytest.fixture
def bctx(box):
    return BrokerCtx(data=str(box.data), roots=[str(box.work)], protect=[str(box.data)], conversation_id="7")


def wrap(body: str) -> list[str]:
    quoted = body.replace("'", "'\"'\"'")
    return [f"python -c '{quoted}'", f"python3 -c '{quoted}'", f"python <<'EOF'\n{body}\nEOF", f"sudo python -c '{quoted}'"]


PORT_CALLS = [
    "curl http://127.0.0.1:4002", "curl localhost:4001", "nc 127.0.0.1:4002", "python -c \"import requests; requests.get('http://localhost:4002')\"",
    "curl http://localhost:7497/", "curl http://127.0.0.1:7496", "telnet localhost:4001", "wget http://127.0.0.1:4001/x",
]


@pytest.mark.parametrize("command", PORT_CALLS)
def test_a_socket_to_a_gateway_or_tws_api_port_is_real_money(box, command):
    assert box.bash(command) == "real_money", command


@pytest.mark.parametrize("command", ["curl http://127.0.0.1:40020", "curl http://localhost:14001/", "curl http://localhost:7498", "curl http://127.0.0.1:8002",
                                     "curl http://localhost:3000"])
def test_other_ports_are_free(box, command):
    assert box.bash(command) is None, command


IMPORTS = ["import ib_async", "from ib_async import IB", "import os, ib_async as ib", "import ib_insync", "from ib_insync import *", "from ibapi.client import EClient",
           "import ibapi.wrapper", "importlib.import_module('ib_async')", "__import__('ibapi')", "import json, sys\nfrom ib_async import IB\nIB().connect('x', 1, 1)"]


@pytest.mark.parametrize("body", IMPORTS)
def test_code_that_imports_a_library_of_interactive_brokers_is_real_money(box, body):
    for command in wrap(body):
        assert box.bash(command) == "real_money", command
    (box.work / "m.py").write_text(body + "\n")
    assert box.bash("python m.py") == "real_money"                                # writing the file is free, as for the modules of Hokma: running it is not


@pytest.mark.parametrize("body", ["import ibapix", "import requests", "x = 'ib_async is a library'", "print('ibapi')", "import hokma_ib_async_notes", "from mylib import ib_async_x"])
def test_code_that_only_looks_alike_is_free(box, body):
    for command in wrap(body):
        assert box.bash(command) is None, command


def test_the_hook_and_the_broker_of_permissions_say_the_same(box, bctx):
    for command in ("curl http://127.0.0.1:4002", "python -c 'from ib_async import IB'"):
        done = box.run_hook({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(box.work)})
        assert done.returncode == 2 and "HOKMA_BLOCKED real_money" in done.stderr, command
        verdict = check("Bash", {"command": command}, cwd=str(box.work), ctx=bctx)
        assert verdict.allowed is False and verdict.rule == "real_money", command


def test_the_lists_are_in_the_file_of_the_brokers():
    data = json.loads(open(hardblock.BROKERS_FILE, encoding="utf-8").read())
    assert data["libraries"] == ["ib_async", "ib_insync", "ibapi"]
    joined = " ".join(data["url_patterns"])
    for port in ("4001", "4002", "7496", "7497"):
        assert port in joined
    assert hardblock.load_brokers()["libraries"] == data["libraries"]
