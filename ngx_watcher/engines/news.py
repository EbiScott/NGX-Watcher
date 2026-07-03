"""Market news and regulatory watcher, fed by Google News RSS.

Google News RSS is unofficial, undocumented behaviour - useful precisely
because it needs no key, but it can change or break at any time. Every fetch
is therefore individually fault-isolated: a broken feed logs a warning and
that query is skipped for the cycle; nothing propagates.

Relevance and duplication are handled with plain string algorithms, kept
deliberately proportionate for v1 (no LLM, no NLP stack):

- relevance  = word-boundary phrase matching against two hand-built keyword
  sets (regulator/policy phrases, watchlist company aliases). Headlines are
  short and Nigerian financial headlines name their subjects, so keyword
  recall is high and the failure mode (a missed oblique headline) is cheap.

- duplication = Jaccard similarity on normalised title token SETS:
  |A ∩ B| / |A ∪ B|. The same story from two outlets shares most content
  words in different order; token sets ignore order and length, so
  "CBN raises MPR to 27.5%" vs "MPR raised to 27.5% by CBN" score ~1.0.
  Threshold is configurable (news_dup_jaccard, default 0.6).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser
import httpx

from ngx_watcher.models import NewsItem, Signal
from ngx_watcher.storage.repos import NewsRepo

log = logging.getLogger(__name__)

TRUSTED_SITES = ["nairametrics.com", "businessday.ng", "proshare.co", "thisdaylive.com"]

# Phrases that make a headline urgent on their own: monetary policy actions
# and market-structure changes. Matched on word boundaries, lowercase.
POLICY_REALTIME_PHRASES = [
    "mpc", "monetary policy", "interest rate", "policy rate", "mpr",
    "cash reserve ratio", "recapitalisation", "recapitalization",
]
# Regulator / market phrases that make a headline digest-worthy context.
MARKET_DIGEST_PHRASES = [
    "cbn", "central bank of nigeria", "sec nigeria",
    "securities and exchange commission", "ngx", "nigerian exchange",
    "all-share index", "all share index", "stock market", "equities market",
    "dividend",
]

# A cold start (empty dedup ledger + 2-day query window) can judge dozens of
# headlines real-time at once; beyond this many per run the rest demote to
# the digest. Steady-state runs rarely hit it.
MAX_REALTIME_PER_RUN = 5

_STOPWORDS = frozenset(
    "a an and are as at be but by for from has have in is it its of on or "
    "the to was were will with over after amid says say said".split()
)
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def strip_publisher(title: str) -> str:
    """Google News titles end with ' - Publisher'; drop that suffix so the
    same story from two outlets compares on content only."""
    head, sep, tail = title.rpartition(" - ")
    return head if sep and len(tail) < 40 else title


def normalise(title: str) -> str:
    return _PUNCT.sub(" ", strip_publisher(title).lower())


def tokenize(title: str) -> set[str]:
    return {w for w in normalise(title).split()
            if w not in _STOPWORDS and len(w) > 2}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _phrase_hit(text: str, phrases: list[str]) -> str | None:
    for p in phrases:
        if re.search(rf"\b{re.escape(p)}\b", text):
            return p
    return None


class NewsWatcher:
    def __init__(self, http: httpx.AsyncClient, repo: NewsRepo,
                 aliases: dict[str, list[str]]) -> None:
        self._http = http
        self._repo = repo
        self._aliases = aliases  # symbol -> lowercase phrases incl. company name

    # --- query construction ---------------------------------------------
    def build_queries(self) -> list[str]:
        """A handful of focused queries beats one giant one - Google trims
        long q= strings, and per-query failure isolation is finer-grained."""
        site_filter = " OR ".join(f"site:{s}" for s in TRUSTED_SITES)
        queries = [
            # Regulators / policy from anywhere (official news travels fast).
            '(CBN OR "Central Bank of Nigeria" OR MPC OR "SEC Nigeria") when:2d',
            # Broad market coverage restricted to the trusted financial press.
            f'(NGX OR "Nigerian Exchange" OR "All-Share") ({site_filter}) when:2d',
        ]
        # Watchlist company names, chunked so each query stays short.
        names = [phrases[0] for phrases in self._aliases.values() if phrases]
        for i in range(0, len(names), 8):
            chunk = " OR ".join(f'"{n}"' for n in names[i:i + 8])
            queries.append(f"({chunk}) when:2d")
        return queries

    @staticmethod
    def _feed_url(query: str) -> str:
        return ("https://news.google.com/rss/search?"
                f"q={quote_plus(query)}&hl=en-NG&gl=NG&ceid=NG:en")

    # --- fetching ---------------------------------------------------------
    async def _fetch_one(self, query: str) -> list[NewsItem]:
        url = self._feed_url(query)
        try:
            resp = await self._http.get(url, follow_redirects=True)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("News feed fetch failed (%s...): %s", query[:40], exc)
            return []
        # feedparser is synchronous C-ish parsing work; to_thread keeps the
        # event loop free while it chews.
        parsed = await asyncio.to_thread(feedparser.parse, resp.content)
        if parsed.bozo and not parsed.entries:
            log.warning("News feed unparseable (%s...): %s",
                        query[:40], getattr(parsed, "bozo_exception", "?"))
            return []
        items: list[NewsItem] = []
        for e in parsed.entries[:25]:
            title = getattr(e, "title", "") or ""
            link = getattr(e, "link", "") or ""
            if not title or not link:
                continue
            published = None
            if getattr(e, "published_parsed", None):
                published = datetime(*e.published_parsed[:6], tzinfo=timezone.utc)
            source = None
            if getattr(e, "source", None):
                source = getattr(e.source, "title", None)
            items.append(NewsItem(title=title, link=link,
                                  source=source, published_at=published))
        return items

    # --- the full cycle ----------------------------------------------------
    async def run(self, dup_threshold: float) -> list[Signal]:
        signals: list[Signal] = []
        seen_tokens = self._repo.recent_token_sets(days=3)
        realtime_used = 0

        for query in self.build_queries():
            for item in await self._fetch_one(query):
                # Exact dedup: same URL already stored (also catches the same
                # story appearing under several of our queries).
                if self._repo.link_exists(item.link):
                    continue
                tokens = tokenize(item.title)
                # Near-dup: same story, different outlet/wording.
                if any(jaccard(tokens, prev) >= dup_threshold for prev in seen_tokens):
                    log.debug("Near-duplicate skipped: %s", item.title)
                    continue

                text = normalise(item.title)
                matched_symbols = [
                    sym for sym, phrases in self._aliases.items()
                    if _phrase_hit(text, phrases)
                ]
                policy_hit = _phrase_hit(text, POLICY_REALTIME_PHRASES)
                market_hit = _phrase_hit(text, MARKET_DIGEST_PHRASES)

                if not (matched_symbols or policy_hit or market_hit):
                    continue  # fetched but irrelevant - do not store, do not alert

                seen_tokens.append(tokens)
                matched_desc = ",".join(matched_symbols) or policy_hit or market_hit
                self._repo.add(item, tokens, matched_desc)

                tier = "realtime" if (matched_symbols or policy_hit) else "digest"
                if tier == "realtime":
                    realtime_used += 1
                    if realtime_used > MAX_REALTIME_PER_RUN:
                        tier = "digest"
                clean_title = strip_publisher(item.title)
                subject = matched_symbols[0] if matched_symbols else None
                link_hash = hashlib.sha1(item.link.encode()).hexdigest()[:16]
                signals.append(Signal(
                    category="news", tier=tier, symbol=subject,
                    headline=clean_title[:200],
                    detail=(f'{item.source or "News"} — {item.link}'),
                    dedup_key=f"news|{link_hash}",
                ))
        return signals
