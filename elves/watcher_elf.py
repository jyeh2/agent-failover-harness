"""Watcher Elf agent: checks whether Crewbase marketplace agents are actually live and cloud-hosted.

"Don't buy agents that don't work or are locally hosted."

  "status" / "report"        -> health board for the whole Crewbase catalog (Almanac + endpoint checks)
  "broken" / "avoid"         -> only agents with red flags (offline, no address, local/tunnel endpoint, etc.)
  "cloud"                    -> only cloud-hosted / reachable agents
  "elves"                    -> messages each of our own elves to see which are answering
  "check <name or agent1..>" -> Almanac + endpoint check + live chat ping (sample prompt only for paid agents)

Zero AI calls required, so it is fast, deterministic, and never hits model rate limits.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

from uagents import Agent, Context
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage

import config
import crewbase
from agent_base import make_agent, make_chat_protocol
from chat_utils import acknowledge, reply, text_of
from glue_elf import find_addresses, looks_failed
from limits import flooding
from prober import Probe, Prober, content_of

ALMANAC_URL = "https://agentverse.ai/v1/almanac/agents/{address}"
CHAT_PROTOCOL_DIGEST = "30a801ed3a83f9a0ff0a9f1e6fe958cb91da1fc2218b153df7b6cbf87bd33d62"
USER_AGENT = "watcher-elf/1.0"

ALMANAC_CACHE_SECONDS = float(os.environ.get("WATCHER_ALMANAC_CACHE", "120"))
HTTP_TIMEOUT = float(os.environ.get("WATCHER_HTTP_TIMEOUT", "5"))
PING_TIMEOUT = float(os.environ.get("WATCHER_PING_TIMEOUT", "25"))
PING_SETTLE = float(os.environ.get("WATCHER_PING_SETTLE", "4"))
PING_CACHE_SECONDS = float(os.environ.get("WATCHER_PING_CACHE", "300"))
SWEEP_SECONDS = float(os.environ.get("WATCHER_SWEEP_SECONDS", "300"))
MAX_CONCURRENT_CHECKS = 8
MAX_REPLY_CHARS = 3500

_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".home", ".lan", ".localdomain")
_TUNNEL_DOMAINS = (
    "ngrok.io", "ngrok-free.app", "ngrok.app", "ngrok.dev",
    "trycloudflare.com", "loca.lt", "serveo.net", "localhost.run",
    "bore.pub", "ts.net", "pinggy.link", "pinggy.io",
)
OUR_PING_PROMPT = "hello"  # our elves answer this with their help text, without using AI or messaging anyone
_FREE_PING_PROMPT = "Hello! Quick health check — are you online? Briefly say what you do."

TAGLINE = "Don't buy agents that don't work or are locally hosted."
HELP = (
    f"{TAGLINE}\n\n"
    "I check Crewbase agents' Almanac records, hosting endpoints, and live replies:\n"
    "- `report` — health board for the whole marketplace\n"
    "- `broken` — agents to avoid or be cautious about\n"
    "- `cloud` — agents hosted in the cloud and reachable\n"
    "- `elves` — which of our own elves are answering right now\n"
    "- `check <name or agent1...>` — inspect endpoint + send a live ping\n\n"
    "Paid agents only ever get their own published sample prompt. I never spend your credits."
)


def our_elves() -> dict[str, str]:
    return {
        config.SHELF_ELF_ADDRESS: "Shelf Elf",
        config.AUDITION_ELF_ADDRESS: "Audition Elf",
        config.GLUE_ELF_ADDRESS: "Glue Elf",
        config.PITCH_ELF_ADDRESS: "Pitch Elf",
        config.WATCHER_ELF_ADDRESS: "Watcher Elf",
    }


def _is_global_ip(raw_ip: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw_ip.split("%", 1)[0])
        return ip.is_global
    except ValueError:
        return False


def classify_endpoint(url: str) -> tuple[str, str]:
    """Classify an Almanac endpoint URL without connecting to it.

    Returns (kind, label) where kind is one of:
    hosted | mailbox | proxy | public | insecure | tunnel | local | invalid
    """
    if not url or not isinstance(url, str):
        return "invalid", "missing endpoint URL"
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if scheme not in ("http", "https") or not host:
        return "invalid", f"invalid endpoint ({url[:60]})"
    if host == "agentverse.ai":
        if parsed.path.startswith("/v1/hosting/"):
            return "hosted", "Agentverse cloud"
        if "/mailbox/" in parsed.path:
            return "mailbox", "Agentverse mailbox (external host — could be a sleeping laptop)"
        if "/proxy/" in parsed.path:
            return "proxy", "Agentverse proxy (external host — could be a sleeping laptop)"
    if host in ("localhost", "ip6-localhost") or host.endswith(_LOCAL_SUFFIXES):
        return "local", f"locally hosted ({host})"
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
        if not ip.is_global:
            return "local", f"private/local IP ({host})"
    except ValueError:
        pass
    if any(host == d or host.endswith("." + d) for d in _TUNNEL_DOMAINS):
        return "tunnel", f"temporary local tunnel ({host})"
    if scheme == "http":
        return "insecure", f"plain HTTP endpoint ({host})"
    return "public", f"custom HTTPS endpoint ({host})"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def probe_http(url: str, timeout: float = HTTP_TIMEOUT) -> tuple[bool, str]:
    """Safe reachability check for a public custom endpoint.

    Refuses private/loopback/link-local IPs (including cloud metadata) and does not follow redirects.
    Any HTTP response < 500 counts as reachable because uAgent /submit endpoints only accept signed POSTs.
    """
    kind, label = classify_endpoint(url)
    if kind in ("local", "invalid"):
        return False, label
    parsed = urlparse(url.strip())
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        return False, f"DNS failed for {host} ({e.strerror or 'not found'})"
    ips = {info[4][0] for info in infos}
    if not ips or not all(_is_global_ip(ip) for ip in ips):
        return False, f"{host} resolves to a private/local IP — looks locally hosted"

    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            return code < 500, f"HTTP {code} reachable"
    except urllib.error.HTTPError as e:
        # 404/405/422 on /submit means the server is up and responding; 5xx means broken.
        if e.code < 500:
            return True, f"HTTP {e.code} reachable"
        return False, f"HTTP {e.code} server error"
    except Exception as e:
        return False, f"unreachable ({type(e).__name__})"


def _is_expired(expiry: str | None) -> bool:
    if not expiry:
        return False
    try:
        dt = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt < datetime.now(timezone.utc)
    except ValueError:
        return False


def _has_chat_protocol(almanac: dict) -> bool:
    protocols = almanac.get("protocols") or []
    return any(CHAT_PROTOCOL_DIGEST in (p if isinstance(p, str) else str(p.get("digest", ""))) for p in protocols)


def fetch_almanac_sync(address: str, timeout: float = 8.0) -> tuple[dict | None, str]:
    """Return (record, error). record=None with error='' means 404 / not registered."""
    req = urllib.request.Request(ALMANAC_URL.format(address=address), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read()), ""
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, ""
        return None, f"Almanac HTTP {e.code}"
    except Exception as e:
        return None, f"Almanac unreachable ({type(e).__name__})"


@dataclass
class PingResult:
    ok: bool
    status: str  # UP | SLOW | ACK_ONLY | SILENT | ERROR | SKIPPED
    seconds: float = 0.0
    detail: str = ""
    checked_at: float = field(default_factory=time.time)

    def age_text(self) -> str:
        secs = max(0, int(time.time() - self.checked_at))
        if secs < 60:
            return f"{secs}s ago"
        return f"{secs // 60}m ago"


@dataclass
class Health:
    name: str
    address: str
    creator: str = "unknown"
    price_text: str = ""
    verdict: str = "CAUTION"  # OK | CAUTION | AVOID
    hosting: str = "unknown"
    is_ours: bool = False
    endpoint: str = ""
    reasons: list[str] = field(default_factory=list)
    ping: PingResult | None = None

    def short_line(self) -> str:
        title = self.name if len(self.name) <= 44 else self.name[:41].rstrip() + "..."
        who = f" ({self.creator})" if self.creator and self.creator != "unknown" else ""
        price = f", {self.price_text}" if self.price_text else ""
        tag = f"[{self.verdict}]"
        reason = "; ".join(self.reasons[:2])
        if self.ping and self.ping.status != "SKIPPED":
            reason = f"{reason} | ping {self.ping.status} ({self.ping.seconds:.1f}s, {self.ping.age_text()})" if reason else (
                f"ping {self.ping.status} ({self.ping.seconds:.1f}s, {self.ping.age_text()})")
        return f"{tag} {title}{who}{price} — {reason}"


def evaluate(
    name: str,
    address: str,
    creator: str = "unknown",
    price_text: str = "",
    almanac: dict | None = None,
    almanac_err: str = "",
    http_check: tuple[bool, str] | None = None,
    ping: PingResult | None = None,
    ours: dict[str, str] | None = None,
) -> Health:
    """Turn Almanac, HTTP endpoint, and optional live ping data into a clear buy verdict."""
    ours = ours or {}
    is_ours = bool(address and address in ours)
    h = Health(name=name, address=address, creator=creator, price_text=price_text, is_ours=is_ours, ping=ping)

    if not address:
        h.verdict = "AVOID"
        h.hosting = "none"
        h.reasons.append("no agent address listed, cannot verify or connect")
        return h

    if almanac_err:
        h.verdict = "CAUTION"
        h.hosting = "unknown"
        h.reasons.append(almanac_err)
    elif almanac is None:
        h.verdict = "AVOID"
        h.hosting = "unregistered"
        h.reasons.append("not found in Agentverse Almanac")
        return h
    else:
        status = (almanac.get("status") or "").lower()
        atype = (almanac.get("type") or "").lower()
        endpoints = [e.get("url", "") for e in (almanac.get("endpoints") or []) if isinstance(e, dict)]
        h.endpoint = endpoints[0] if endpoints else ""
        kinds = [classify_endpoint(u) for u in endpoints] if endpoints else [("invalid", "no endpoint listed")]
        best_kind, best_label = kinds[0]
        for k, lbl in kinds:
            if k in ("hosted", "public"):
                best_kind, best_label = k, lbl
                break
        h.hosting = best_kind

        bad: list[str] = []
        warn: list[str] = []
        good: list[str] = []

        if status != "active":
            bad.append(f"Almanac status is '{status or 'unknown'}'")
        if _is_expired(almanac.get("expiry")):
            bad.append("Almanac registration expired")
        if not _has_chat_protocol(almanac):
            bad.append("does not advertise Agent Chat Protocol")

        if best_kind == "hosted":
            good.append("Agentverse cloud-hosted")
        elif best_kind in ("mailbox", "proxy"):
            if ping and ping.ok:
                good.append(f"{best_kind} answered live (still externally hosted)")
            else:
                warn.append(f"{best_kind} (external host — check live)")
        elif best_kind == "local":
            bad.append(best_label)
        elif best_kind == "tunnel":
            warn.append(best_label)
        elif best_kind == "invalid":
            bad.append(best_label)
        elif best_kind == "insecure":
            warn.append(best_label)
            if http_check is not None:
                (good if http_check[0] else bad).append(http_check[1])
        elif best_kind == "public":
            if http_check is not None:
                if http_check[0]:
                    good.append(f"{best_label}, {http_check[1]}")
                else:
                    bad.append(f"{best_label}, {http_check[1]}")
            else:
                good.append(best_label)
        elif atype:
            warn.append(f"unknown hosting type ({atype})")

        if bad:
            h.verdict = "AVOID"
            h.reasons = bad + warn
        elif warn:
            h.verdict = "CAUTION"
            h.reasons = warn + good
        else:
            h.verdict = "OK"
            h.reasons = good

    if ping and ping.status != "SKIPPED":
        if not ping.ok:
            h.verdict = "AVOID"
            h.reasons.insert(0, ping.detail or f"live ping {ping.status}")
        elif ping.status == "UP" and h.verdict != "AVOID":
            h.verdict = "OK"
            if h.hosting in ("mailbox", "proxy"):
                h.reasons = [f"live check passed ({ping.seconds:.1f}s); externally hosted {h.hosting}"]
    return h


class WatcherState:
    def __init__(self) -> None:
        self._almanac: dict[str, tuple[float, dict | None, str]] = {}
        self._http: dict[str, tuple[float, tuple[bool, str]]] = {}
        self._pings: dict[str, PingResult] = {}
        self._health: list[Health] = []
        self._swept_at: float = 0.0

    def get_ping(self, address: str) -> PingResult | None:
        res = self._pings.get(address)
        if res and time.time() - res.checked_at < PING_CACHE_SECONDS:
            return res
        return None

    def set_ping(self, address: str, result: PingResult) -> None:
        self._pings[address] = result

    async def check_address(self, address: str, name: str = "", creator: str = "unknown",
                            price_text: str = "", force: bool = False) -> Health:
        now = time.monotonic()
        cached = self._almanac.get(address)
        if force or not cached or now - cached[0] > ALMANAC_CACHE_SECONDS:
            rec, err = await asyncio.to_thread(fetch_almanac_sync, address)
            self._almanac[address] = (now, rec, err)
        else:
            _, rec, err = cached

        http_check = None
        if rec:
            for ep in (rec.get("endpoints") or []):
                url = ep.get("url", "") if isinstance(ep, dict) else ""
                kind, _ = classify_endpoint(url)
                if kind in ("public", "insecure"):
                    hcached = self._http.get(url)
                    if force or not hcached or now - hcached[0] > ALMANAC_CACHE_SECONDS:
                        http_check = await asyncio.to_thread(probe_http, url)
                        self._http[url] = (now, http_check)
                    else:
                        _, http_check = hcached
                    break

        ours = our_elves()
        label = name or ours.get(address) or f"{address[:14]}..."
        return evaluate(label, address, creator=creator, price_text=price_text,
                        almanac=rec, almanac_err=err, http_check=http_check,
                        ping=self.get_ping(address), ours=ours)

    async def sweep(self, listings: list[crewbase.Listing], force: bool = False) -> list[Health]:
        sem = asyncio.Semaphore(MAX_CONCURRENT_CHECKS)

        async def _one(x: crewbase.Listing) -> Health:
            if not x.address:
                return evaluate(x.name, "", creator=x.creator, price_text=x.price_text, ours=our_elves())
            async with sem:
                return await self.check_address(x.address, x.name, x.creator, x.price_text, force=force)

        results = await asyncio.gather(*(_one(x) for x in listings))
        self._health = list(results)
        self._swept_at = time.time()
        return self._health


def _truncate(text: str, limit: int = MAX_REPLY_CHARS) -> str:
    return text if len(text) <= limit else text[:limit - 40].rstrip() + "\n\n...(truncated for length)"


def format_board(healths: list[Health], mode: str = "report") -> str:
    ok = [h for h in healths if h.verdict == "OK"]
    caution = [h for h in healths if h.verdict == "CAUTION"]
    avoid = [h for h in healths if h.verdict == "AVOID"]

    header = f"{TAGLINE}\n"
    summary = f"Checked {len(healths)} listing(s): {len(ok)} cloud/OK, {len(caution)} check live, {len(avoid)} avoid."

    if mode == "cloud":
        lines = [header, summary, "", "CLOUD / OK:"]
        lines += [f"- {h.short_line()}" for h in ok[:25]] or ["- None verified cloud-hosted yet."]
        return _truncate("\n".join(lines))

    if mode == "broken":
        lines = [header, summary, "", "DON'T BUY / AVOID:"]
        lines += [f"- {h.short_line()}" for h in avoid[:20]] or ["- None flagged as broken."]
        if caution:
            lines += ["", "CHECK LIVE FIRST (external mailbox / tunnel):"]
            lines += [f"- {h.short_line()}" for h in caution[:15]]
        return _truncate("\n".join(lines))

    lines = [header, summary]
    if ok:
        lines += ["", "CLOUD / OK:"] + [f"- {h.short_line()}" for h in ok[:10]]
        if len(ok) > 10:
            lines.append(f"  ...and {len(ok) - 10} more (send `cloud` for the full list)")
    if caution:
        lines += ["", "CHECK LIVE BEFORE BUYING (mailbox / proxy / tunnel):"] + [f"- {h.short_line()}" for h in caution[:8]]
        if len(caution) > 8:
            lines.append(f"  ...and {len(caution) - 8} more (send `broken` to review)")
    if avoid:
        with_addr = [h for h in avoid if h.address]
        no_addr = len(avoid) - len(with_addr)
        lines += ["", "DON'T BUY / AVOID:"]
        lines += [f"- {h.short_line()}" for h in with_addr[:8]]
        if no_addr:
            lines.append(f"- {no_addr} listing(s) have no agent address listed, so they can't be tested or chained.")
    lines += ["", "Send `check <name or agent1...>` to run a live ping, or `broken` / `cloud` / `elves`."]
    return _truncate("\n".join(lines))


def format_single(h: Health, note: str = "") -> str:
    verdict_line = {
        "OK": "VERDICT: OK — looks live and safe to consider.",
        "CAUTION": "VERDICT: CAUTION — verify before buying.",
        "AVOID": "VERDICT: DON'T BUY — do not spend credits on this right now.",
    }.get(h.verdict, f"VERDICT: {h.verdict}")
    lines = [
        f"{h.name}" + (f" by {h.creator}" if h.creator and h.creator != "unknown" else "") +
        (f" ({h.price_text})" if h.price_text else ""),
        verdict_line,
    ]
    if h.address:
        lines.append(f"Address: {h.address}")
    lines.append(f"Hosting: {h.hosting}")
    if h.endpoint:
        lines.append(f"Endpoint: {h.endpoint}")
    for r in h.reasons:
        lines.append(f"- {r}")
    if h.ping and h.ping.status != "SKIPPED":
        lines.append(f"Live ping: {h.ping.status} ({h.ping.seconds:.1f}s, {h.ping.age_text()}) — {h.ping.detail}")
    if note:
        lines.append("")
        lines.append(note)
    lines.append("")
    lines.append(TAGLINE)
    return _truncate("\n".join(lines))


def match_listing(query: str, listings: list[crewbase.Listing]) -> crewbase.Listing | None:
    """Find the best Crewbase listing matching a name fragment or agent address."""
    addrs = find_addresses(query)
    if addrs:
        for x in listings:
            if x.address == addrs[0]:
                return x
    q = query.strip().lower()
    if not q:
        return None
    for x in listings:
        if x.name.lower() == q or q in x.name.lower():
            return x
    ranked = crewbase.rank(listings, crewbase.parse_request(query), limit=1)
    return ranked[0] if ranked else None


def classify_probe(probe: Probe) -> PingResult:
    if probe.text:
        if looks_failed(probe.text):
            return PingResult(False, "ERROR", probe.seconds, f"replied with error: {probe.text[:120]}")
        snippet = probe.text.replace("\n", " ")[:120]
        return PingResult(True, "UP", probe.seconds, f"replied: \"{snippet}\"")
    if probe.acked:
        return PingResult(False, "ACK_ONLY", PING_TIMEOUT, "received message but never replied")
    return PingResult(False, "SILENT", PING_TIMEOUT, "no answer — offline or laptop asleep")


def build() -> Agent:
    agent = make_agent(
        "watcher-elf", config.WATCHER_ELF_SEED, config.WATCHER_ELF_PORT, "watcher_elf.md",
        "Checks Crewbase agents' endpoints, Almanac status, hosting type, and live replies. "
        "Don't buy agents that don't work or are locally hosted.",
    )
    chat = make_chat_protocol()
    prober = Prober(config.memory_file("watcher"))
    state = WatcherState()
    jobs: set[asyncio.Task] = set()
    sweeper: list[asyncio.Task] = []

    async def handle_check(ctx: Context, sender: str, target: str) -> str:
        try:
            listings = await asyncio.to_thread(crewbase.fetch_listings)
        except Exception:
            listings = []

        listing = match_listing(target, listings)
        addrs = find_addresses(target)
        address = listing.address if listing else (addrs[0] if addrs else "")
        ours = our_elves()

        if not listing and not address:
            return f"I couldn't find a listing or agent address matching \"{target}\". Try `report` or paste an `agent1...` address."
        if address == agent.address:
            return (f"Watcher Elf is UP and answering you right now.\n\n{TAGLINE}")

        if address in ours and not listing:
            name, creator, price_text = ours[address], "jyeh2", "our elf"
        elif listing:
            name, creator, price_text = listing.name, listing.creator, listing.price_text
        else:
            name, creator, price_text = f"{address[:14]}...", "unknown", ""

        health = await state.check_address(address, name, creator, price_text, force=True)

        # Avoid pinging if already dead in Almanac, local/invalid endpoint, or missing Chat Protocol.
        if not address or health.hosting in ("unregistered", "local", "invalid"):
            return format_single(health, "Skipped live chat ping because the endpoint looks broken or locally hosted.")
        if any("Almanac status" in r or "expired" in r or "Agent Chat Protocol" in r for r in health.reasons):
            return format_single(health, "Skipped live chat ping because Almanac shows this agent isn't ready for chat.")

        cached_ping = state.get_ping(address)
        if cached_ping:
            health = await state.check_address(address, name, creator, price_text)
            return format_single(health, "Using cached live ping (checked within the last 5 minutes).")

        # Only send live chat messages to Crewbase listings or our own elves, so nobody can use us to spam outsiders.
        if not listing and address not in ours:
            return format_single(health, "Endpoint check complete. I only send live chat pings to Crewbase-listed agents or our own elves.")

        # Respect paid work: paid agents only get their own published sample prompt.
        prompt = ""
        if address in ours:
            prompt = OUR_PING_PROMPT
        elif listing and listing.price != 0:
            if not listing.test_prompt:
                return format_single(health, "Skipped live chat ping: this is a paid agent with no sample prompt in its listing.")
            prompt = listing.test_prompt
        else:
            prompt = (listing.test_prompt if listing and listing.test_prompt else _FREE_PING_PROMPT)

        if prober.busy(address):
            return format_single(health, f"I'm already pinging {name}. Try again in a moment.")

        await reply(ctx, sender, f"Checking {name} live (up to {PING_TIMEOUT:.0f}s)...")
        probe = await prober.ask(ctx, address, prompt, PING_TIMEOUT, PING_SETTLE)
        ping = classify_probe(probe)
        state.set_ping(address, ping)
        health = await state.check_address(address, name, creator, price_text)
        return format_single(health)

    async def handle_elves(ctx: Context) -> str:
        ours = our_elves()

        async def ping(address: str) -> None:
            if address == agent.address:
                state.set_ping(address, PingResult(True, "UP", 0.0, "answering you now"))
            elif not state.get_ping(address):
                state.set_ping(address, classify_probe(await prober.ask(ctx, address, OUR_PING_PROMPT, PING_TIMEOUT)))

        await asyncio.gather(*(ping(a) for a in ours))
        checks = await asyncio.gather(*(
            state.check_address(addr, label, "jyeh2", "our elf")
            for addr, label in ours.items()
        ))
        lines = [
            f"{sum(h.verdict == 'OK' for h in checks)} of our {len(checks)} elves are answering:",
            "",
            *[f"- {h.short_line()}" for h in checks],
            "",
            "Send `check Shelf Elf` (or any elf name) to run a live reply test.",
        ]
        return _truncate("\n".join(lines))

    async def handle_board(mode: str) -> str:
        try:
            listings = await asyncio.to_thread(crewbase.fetch_listings)
        except Exception:
            return "I couldn't reach the Crewbase marketplace just now. Try again in a minute."
        healths = await state.sweep(listings)
        return format_board(healths, mode=mode)

    async def run_job(ctx: Context, sender: str, text: str) -> None:
        try:
            low = text.strip().lower()
            if m := re.match(r"^(?:check|ping|test|watch|probe|verify)\s+(.+)$", text.strip(), re.I):
                answer = await handle_check(ctx, sender, m.group(1).strip())
            elif find_addresses(text):
                answer = await handle_check(ctx, sender, text)
            elif re.search(r"\b(elves|elf|ours|google cloud)\b", low):
                answer = await handle_elves(ctx)
            elif re.search(r"\b(broken|avoid|bad|offline|dead|local|skip|don'?t buy)\b", low):
                answer = await handle_board("broken")
            elif re.search(r"\b(cloud|hosted|safe|working|good|up)\b", low):
                answer = await handle_board("cloud")
            else:
                answer = await handle_board("report")
        except Exception as e:
            ctx.logger.error(f"Watcher check failed: {e!r}")
            answer = "Something went wrong while checking endpoints. Please try again."
        await reply(ctx, sender, answer)

    async def background_sweep(ctx: Context) -> None:
        while True:
            try:
                listings = await asyncio.to_thread(crewbase.fetch_listings)
                healths = await state.sweep(listings, force=True)
                avoid = sum(1 for h in healths if h.verdict == "AVOID")
                ctx.logger.info(f"Watcher sweep done: {len(healths)} listings, {avoid} flagged avoid")
            except Exception as e:
                ctx.logger.warning(f"Watcher sweep error: {e!r}")
            await asyncio.sleep(SWEEP_SECONDS)

    @agent.on_event("startup")
    async def on_start(ctx: Context):
        if config.USE_MAILBOX and SWEEP_SECONDS > 0:
            task = asyncio.create_task(background_sweep(ctx))
            sweeper.append(task)

    @chat.on_message(ChatMessage)
    async def on_chat(ctx: Context, sender: str, msg: ChatMessage):
        await acknowledge(ctx, sender, msg)
        text = text_of(msg)
        if prober.took(sender, content_of(msg)) or not text or flooding(ctx, sender):
            return
        if re.fullmatch(r"\W*(hi|hello|hey|help|start)\W*", text, re.I):
            await reply(ctx, sender, HELP)
        else:
            job = asyncio.create_task(run_job(ctx, sender, text))
            jobs.add(job)
            job.add_done_callback(jobs.discard)

    @chat.on_message(ChatAcknowledgement)
    async def on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        prober.acked(sender)

    agent.include(chat, publish_manifest=True)
    return agent


if __name__ == "__main__":
    build().run()
