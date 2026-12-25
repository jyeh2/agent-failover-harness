"""Reads the public Crewbase marketplace catalog and matches listings to a plain English request.

Read only: it uses the same public endpoint the marketplace page loads, and never signs in or buys.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass

CATALOG_URL = "https://hackathons.crewbasecollective.com/api/marketplace/catalog?type=&search="
CACHE_SECONDS = 30  # be polite to the site, however many people ask at once

_ADDRESS = re.compile(r"agent1[a-z0-9]{59}")
_TEST_PROMPT = re.compile(
    r"\b(?:test|try|example|sample)(?: (?:prompts?|it|with|message))?\s*(\([^)]*\))?\s*:\s*(.+?)"
    r"(?=\.?\s*(?:fetch\.ai|agentverse|agent address|address:|price:|demo:|tags:|how to connect|https?:|agent1)|\n|$)",
    re.I)
_BUDGET = re.compile(
    r"(?:under|below|less than|at most|up to|max(?:imum)?(?: of)?|within|<=?)\s*(\d+)|(\d+)\s*credits?\s*(?:or less|max)",
    re.I)
_TYPES = [("mini_project", r"\bmini[ -]?projects?\b"), ("skill", r"\bskills?\b"), ("agent", r"\bagents?\b")]
_STOP = set("""a an and any are at be best can cheap cheapest credit credits do does find for free from get give
i in is it less like looking make makes max me most my need of on one or please show some something than that the thing
this to under up want which with within would you your agent agents skill skills mini project projects listing
listings below maximum who what search all everything have has could help helps""".split())
_SYNONYMS = [
    {"image", "picture", "art", "draw", "drawing", "photo", "illustration", "logo", "card", "visual"},
    {"news", "headline", "journalist", "reporter", "article"},
    {"write", "writer", "writing", "copy", "copywriter", "story", "text", "blog", "content"},
    {"trade", "trader", "trading", "stock", "market", "crypto", "finance", "price"},
    {"persona", "character", "personality", "roleplay"},
    {"video", "clip", "animation", "film"},
    {"music", "song", "audio", "sound", "voice"},
    {"job", "resume", "career", "hiring", "recruiter"},
    {"research", "summarize", "summary", "analysis", "analyst"},
]


@dataclass
class Listing:
    id: str
    name: str
    description: str
    type: str
    price: int | None
    creator: str
    buyers: int
    url: str

    @property
    def address(self) -> str:
        found = _ADDRESS.search(f"{self.description} {self.url}")
        return found.group(0) if found else ""

    @property
    def test_prompt(self) -> str:
        found = _TEST_PROMPT.search(self.description)
        if not found:
            return ""
        prompt = found.group(2).strip().strip("\"'`“”")
        return prompt.replace(" / ", "\n") if "per line" in (found.group(1) or "").lower() else prompt

    @property
    def price_text(self) -> str:
        if self.price is None:
            return "price on approval"
        return "free" if self.price == 0 else f"{self.price} credits"


@dataclass
class Request:
    words: list[str]
    budget: int | None
    type: str


def parse_catalog(data: dict) -> list[Listing]:
    return [Listing(
        id=str(x.get("id", "")), name=x.get("name") or "Untitled", description=x.get("description") or "",
        type=x.get("type") or "", price=x.get("price"), creator=x.get("creator_label") or "unknown",
        buyers=x.get("buyer_count") or 0, url=x.get("public_url") or "",
    ) for x in data.get("listings", [])]


_cache: dict = {"at": 0.0, "listings": []}


def fetch_listings() -> list[Listing]:
    """Blocking. Raises if the site cannot be reached."""
    if not _cache["at"] or time.monotonic() - _cache["at"] > CACHE_SECONDS:
        req = urllib.request.Request(CATALOG_URL, headers={"User-Agent": "shelf-elf/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            _cache.update(listings=parse_catalog(json.loads(r.read())), at=time.monotonic())
    return _cache["listings"]


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z]{2,}", text.lower())]


def parse_request(text: str) -> Request:
    budget = None
    if m := _BUDGET.search(text):
        budget = int(m.group(1) or m.group(2))
    elif re.search(r"\bfree\b", text, re.I):
        budget = 0
    kind = next((t for t, pat in _TYPES if re.search(pat, text, re.I)), "")
    stop = {_stem(w) for w in _STOP}
    return Request([w for w in dict.fromkeys(_words(text)) if w not in stop], budget, kind)


def allowed(listing: Listing, req: Request) -> bool:
    """Hard limits. A listing with no public price stays in, and is labelled as such."""
    if req.type and listing.type != req.type:
        return False
    return req.budget is None or listing.price is None or listing.price <= req.budget


def score(listing: Listing, req: Request) -> float:
    name, body = set(_words(listing.name)), set(_words(listing.description))
    total = 0.0
    for w in req.words:
        related = set().union(*(g for g in _SYNONYMS if w in g)) - {w}
        if w in name:
            total += 3
        elif w in body:
            total += 2
        elif related & name:
            total += 1.5
        elif related & body:
            total += 0.5
    return total


def rank(listings: list[Listing], req: Request, limit: int = 3) -> list[Listing]:
    """Best keyword match first, then cheapest, then most acquired. No keywords means browse."""
    ok = [(score(x, req), x) for x in listings if allowed(x, req)]
    if req.words:
        ok = [(s, x) for s, x in ok if s >= 1]
    ok.sort(key=lambda sx: (-sx[0], sx[1].price if sx[1].price is not None else 10**6, -sx[1].buyers))
    return [x for _, x in ok[:limit]]
