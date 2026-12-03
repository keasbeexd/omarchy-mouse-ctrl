"""A stand-in for host/host.mjs that speaks the same JSON-lines protocol.

`describe` first asks the server for feature report 0 of hidraw2 and
reports the first byte back as the battery percentage, so a test can check
that report requests are served while a request runs. `call` echoes its
arguments. `slow` never answers.
"""

import json
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def wait_hid(hid_id):
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("hid") == hid_id:
            return msg
    sys.exit(0)


for line in sys.stdin:
    msg = json.loads(line)
    op, rid = msg.get("op"), msg.get("id")
    if op == "match":
        send({"id": rid, "ok": True, "match": {"node": "hidraw2", "driver": "FakeClient", "score": 7}})
    elif op == "open":
        send({"id": rid, "ok": True, "session": 1, "driver": "FakeClient"})
    elif op == "describe":
        send({"hid": 1, "op": "get", "node": "hidraw2", "rid": 0, "len": 65})
        reply = wait_hid(1)
        if "error" in reply:
            send({"id": rid, "error": reply["error"]})
            continue
        send({"id": rid, "ok": True,
              "status": {"batteryPercent": int(reply["data"][:2], 16), "batteryState": "Discharging"},
              "methods": ["setPollingRate"], "options": {}})
    elif op == "call":
        send({"id": rid, "ok": True, "result": msg.get("args")})
    elif op == "boom":
        send({"id": rid, "error": "driver exploded"})
    elif op == "slow":
        pass
    elif op == "big":
        sys.stdout.write("x" * (2 << 20))
        sys.stdout.flush()
    elif op == "exit":
        sys.stderr.write("fatal: gone\n")
        sys.exit(1)
