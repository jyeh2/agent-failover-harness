import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crewbase import parse_catalog  # noqa: E402
from prober import Probe  # noqa: E402
from watcher_elf import (  # noqa: E402
    CHAT_PROTOCOL_DIGEST,
    PingResult,
    classify_endpoint,
    classify_probe,
    evaluate,
    format_board,
    format_single,
    match_listing,
    probe_http,
)

ADDR_A = "agent1qwv6j9f3355lvl9tqnk8nvas25wfk2mteckp8plqse2ufsaewyyz7yjy2lj"
ADDR_B = "agent1q0qfcf24dsf8ynqq7fy9nn0yed0nc5y66dx329ury60kmdy4z8ysxzcp0t8"


def _almanac(endpoint, atype="hosted", status="active", protocols=None, days=10):
    expiry = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat().replace("+00:00", "Z")
    return {
        "status": status,
        "type": atype,
        "endpoints": [{"url": endpoint, "weight": 1}] if endpoint else [],
        "protocols": [CHAT_PROTOCOL_DIGEST] if protocols is None else protocols,
        "expiry": expiry,
    }


def test_classify_endpoint_hosting_types():
    assert classify_endpoint("https://agentverse.ai/v1/hosting/submit")[0] == "hosted"
    assert classify_endpoint("https://agentverse.ai/v2/agents/mailbox/submit")[0] == "mailbox"
    assert classify_endpoint("https://agentverse.ai/v2/agents/proxy/submit")[0] == "proxy"
    assert classify_endpoint("https://kingmaker-123.us-central1.run.app/submit")[0] == "public"
    assert classify_endpoint("http://example.com/submit")[0] == "insecure"
    assert classify_endpoint("http://localhost:8004/submit")[0] == "local"
    assert classify_endpoint("http://127.0.0.1:8004/submit")[0] == "local"
    assert classify_endpoint("http://192.168.1.10:8000/submit")[0] == "local"
    assert classify_endpoint("http://169.254.169.254/latest/meta-data")[0] == "local"
    assert classify_endpoint("https://mybox.local/submit")[0] == "local"
    assert classify_endpoint("https://abc123.ngrok-free.app/submit")[0] == "tunnel"
    assert classify_endpoint("https://demo.trycloudflare.com/submit")[0] == "tunnel"
    assert classify_endpoint("")[0] == "invalid"


def test_probe_http_refuses_local_and_metadata_without_connecting():
    ok, reason = probe_http("http://127.0.0.1:1/submit")
    assert not ok
    assert "private/local" in reason
    ok, reason = probe_http("http://169.254.169.254/latest/meta-data")
    assert not ok
    assert "private/local" in reason


def test_evaluate_verdicts():
    # No address -> AVOID
    h_none = evaluate("Mystery Skill", "")
    assert h_none.verdict == "AVOID"
    assert "no agent address" in h_none.reasons[0]

    # Not in Almanac -> AVOID
    h_404 = evaluate("Ghost Bot", ADDR_A, almanac=None)
    assert h_404.verdict == "AVOID"

    # Localhost endpoint -> AVOID
    h_local = evaluate("Laptop Bot", ADDR_A, almanac=_almanac("http://localhost:8000/submit", "custom"))
    assert h_local.verdict == "AVOID"
    assert "locally hosted" in h_local.reasons[0]

    # Tunnel endpoint -> CAUTION
    h_tunnel = evaluate("Tunnel Bot", ADDR_A, almanac=_almanac("https://xyz.ngrok-free.app/submit", "custom"))
    assert h_tunnel.verdict == "CAUTION"
    assert "tunnel" in h_tunnel.reasons[0]

    # Hosted cloud -> OK
    h_cloud = evaluate("Cloud Bot", ADDR_A, almanac=_almanac("https://agentverse.ai/v1/hosting/submit", "hosted"))
    assert h_cloud.verdict == "OK"

    # Mailbox without ping -> CAUTION; with passing ping -> OK; with failing ping -> AVOID
    mb = _almanac("https://agentverse.ai/v2/agents/mailbox/submit", "mailbox")
    assert evaluate("Ext Bot", ADDR_A, almanac=mb).verdict == "CAUTION"
    assert evaluate("Ext Bot", ADDR_A, almanac=mb, ping=PingResult(True, "UP", 2.1, "replied")).verdict == "OK"
    assert evaluate("Ext Bot", ADDR_A, almanac=mb, ping=PingResult(False, "SILENT", 25.0, "no answer")).verdict == "AVOID"

    # Our own elves get no free pass: unproven until they answer
    h_elf = evaluate("Shelf Elf", ADDR_B, almanac=mb, ours={ADDR_B: "Shelf Elf"})
    assert h_elf.is_ours and h_elf.verdict == "CAUTION"
    down = PingResult(False, "SILENT", 25.0, "no answer")
    assert evaluate("Shelf Elf", ADDR_B, almanac=mb, ping=down, ours={ADDR_B: "Shelf Elf"}).verdict == "AVOID"

    # Expired or missing chat protocol -> AVOID
    h_exp = evaluate("Old Bot", ADDR_A, almanac=_almanac("https://agentverse.ai/v1/hosting/submit", days=-2))
    assert h_exp.verdict == "AVOID"
    h_noprot = evaluate("Silent Proto", ADDR_A, almanac=_almanac("https://agentverse.ai/v1/hosting/submit", protocols=[]))
    assert h_noprot.verdict == "AVOID"

    # Public custom endpoint unreachable -> AVOID, reachable -> OK
    custom = _almanac("https://example.run.app/submit", "custom")
    assert evaluate("Down Cloud Run", ADDR_A, almanac=custom, http_check=(False, "HTTP 503 server error")).verdict == "AVOID"
    assert evaluate("Up Cloud Run", ADDR_A, almanac=custom, http_check=(True, "HTTP 405 reachable")).verdict == "OK"


def test_classify_probe():
    assert classify_probe(Probe("hi", parts=["I am online and ready!"], seconds=1.2)).status == "UP"
    assert classify_probe(Probe("hi", parts=["Error: internal server error"], seconds=0.5)).status == "ERROR"
    assert classify_probe(Probe("hi", acked=True)).status == "ACK_ONLY"
    assert classify_probe(Probe("hi", acked=False)).status == "SILENT"


def test_match_listing_and_formatting():
    shelf = parse_catalog({"listings": [
        {"id": "1", "name": "POFI Locutor", "description": f"Radio host {ADDR_A}", "type": "agent", "price": 5, "creator_label": "lopzy_art"},
        {"id": "2", "name": "No Addr Skill", "description": "text only", "type": "skill", "price": 0, "creator_label": "bob"},
    ]})
    assert match_listing("pofi", shelf).name == "POFI Locutor"
    assert match_listing(ADDR_A, shelf).name == "POFI Locutor"

    h_ok = evaluate("POFI Locutor", ADDR_A, "lopzy_art", "5 credits",
                    almanac=_almanac("https://agentverse.ai/v1/hosting/submit"))
    h_bad = evaluate("No Addr Skill", "", "bob", "free")
    board = format_board([h_ok, h_bad], mode="report")
    assert "Don't buy" in board
    assert "POFI Locutor" in board
    assert "no agent address listed" in board
    single = format_single(h_ok)
    assert "VERDICT: OK" in single
    assert "Don't buy" in single
