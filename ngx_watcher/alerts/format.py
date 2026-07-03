"""Message formatting for Telegram (HTML parse mode).

Everything user-visible is escaped with html.escape; the only raw HTML is
the markup we emit ourselves. Every message carries the disclaimer - the
tool must never sound more certain than a rule-match is.
"""

from __future__ import annotations

import html
from datetime import date

from ngx_watcher.models import Signal

EMOJI = {"technical": "📈", "dividend": "💰", "fundamental": "🧮", "news": "📰"}
DISCLAIMER = ("Rule-based signals on ~30-min delayed data — context for your "
              "own decisions, not predictions or financial advice.")
MAX_BULLETS = 8


def esc(text: object) -> str:
    return html.escape(str(text), quote=False)


def format_realtime(s: Signal) -> str:
    return (f"{EMOJI[s.category]} <b>{esc(s.headline)}</b>\n"
            f"{esc(s.detail)}\n\n<i>{esc(DISCLAIMER)}</i>")


def _news_bullet(row: dict) -> str:
    """News rows store detail as 'Source — link'; render as a clickable
    title when the link parses, else fall back to plain text."""
    detail = row["detail"] or ""
    src, _, url = detail.rpartition(" — ")
    if url.startswith("http"):
        return (f'• <a href="{html.escape(url, quote=True)}">'
                f'{esc(row["headline"])}</a> ({esc(src or "news")})')
    return f'• {esc(row["headline"])}'


def _section(title: str, bullets: list[str]) -> str:
    shown = bullets[:MAX_BULLETS]
    if len(bullets) > MAX_BULLETS:
        shown.append(f"…and {len(bullets) - MAX_BULLETS} more")
    return f"<b>{title}</b>\n" + "\n".join(shown)


def format_digest(today: date, pending: list[dict],
                  calendar: list[dict],
                  latest_close: dict[str, float | None],
                  lookahead_days: int) -> str:
    by_cat: dict[str, list[dict]] = {}
    for row in pending:
        by_cat.setdefault(row["category"], []).append(row)

    sections: list[str] = []
    for cat, title in [("technical", "📈 Technical"),
                       ("dividend", "💰 Dividends"),
                       ("fundamental", "🧮 Fundamentals screener"),
                       ("news", "📰 News")]:
        rows = by_cat.get(cat, [])
        if not rows:
            continue
        if cat == "news":
            bullets = [_news_bullet(r) for r in rows]
        else:
            bullets = [f'• {esc(r["headline"])}' for r in rows]
        sections.append(_section(title, bullets))

    # Look-ahead calendar: rebuilt from the dividends table every evening -
    # it is a listing, not an alert, so it repeats until the ex-date passes.
    if calendar:
        bullets = []
        for r in calendar:
            close = latest_close.get(r["symbol"])
            yld = f", {r['amount'] / close * 100:.1f}% of ₦{close:,.2f}" if close else ""
            bullets.append(f'• {esc(r["symbol"])} — ₦{r["amount"]:.2f}/share, '
                           f'ex {esc(r["ex_date"])}{yld}')
        sections.append(_section(
            f"📅 Ex-dividend dates, next {lookahead_days} days", bullets))

    header = f"🗞 <b>NGX Daily Digest — {today.strftime('%a %d %b %Y')}</b>"
    body = "\n\n".join(sections) if sections else "Quiet day — no new signals."
    return f"{header}\n\n{body}\n\n<i>{esc(DISCLAIMER)}</i>"
