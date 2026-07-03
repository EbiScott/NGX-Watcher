"""Seed data: initial watchlist, news-matching aliases, default thresholds.

The watchlist below approximates the NGX 30 index constituents (the
exchange's 30 largest / most liquid names, all generally available on Bamboo
and Trove). Mansa Markets does not expose index *constituents* via API, so
this is a hand-maintained snapshot - a known v1 simplification. It only
matters on first run: after that the watchlist lives in the database and is
edited with /watchlist add|remove in Telegram.
"""

# (symbol, company name, sector)
NGX30_SEED: list[tuple[str, str, str]] = [
    ("DANGCEM", "Dangote Cement", "Industrial Goods"),
    ("BUACEMENT", "BUA Cement", "Industrial Goods"),
    ("WAPCO", "Lafarge Africa", "Industrial Goods"),
    ("MTNN", "MTN Nigeria", "Telecommunications"),
    ("AIRTELAFRI", "Airtel Africa", "Telecommunications"),
    ("GTCO", "Guaranty Trust Holding", "Banking"),
    ("ZENITHBANK", "Zenith Bank", "Banking"),
    ("UBA", "United Bank for Africa", "Banking"),
    ("ACCESSCORP", "Access Holdings", "Banking"),
    ("FIRSTHOLDCO", "First HoldCo", "Banking"),
    ("STANBIC", "Stanbic IBTC Holdings", "Banking"),
    ("FIDELITYBK", "Fidelity Bank", "Banking"),
    ("ETI", "Ecobank Transnational", "Banking"),
    ("STERLINGNG", "Sterling Financial Holdings", "Banking"),
    ("SEPLAT", "Seplat Energy", "Oil & Gas"),
    ("OANDO", "Oando", "Oil & Gas"),
    ("GEREGU", "Geregu Power", "Utilities"),
    ("TRANSCORP", "Transnational Corporation", "Conglomerates"),
    ("TRANSCOHOT", "Transcorp Hotels", "Consumer Services"),
    ("BUAFOODS", "BUA Foods", "Consumer Goods"),
    ("NESTLE", "Nestle Nigeria", "Consumer Goods"),
    ("NB", "Nigerian Breweries", "Consumer Goods"),
    ("INTBREW", "International Breweries", "Consumer Goods"),
    ("FLOURMILL", "Flour Mills of Nigeria", "Consumer Goods"),
    ("DANGSUGAR", "Dangote Sugar Refinery", "Consumer Goods"),
    ("NASCON", "NASCON Allied Industries", "Consumer Goods"),
    ("UNILEVER", "Unilever Nigeria", "Consumer Goods"),
    ("CADBURY", "Cadbury Nigeria", "Consumer Goods"),
    ("PRESCO", "Presco", "Agriculture"),
    ("OKOMUOIL", "Okomu Oil Palm", "Agriculture"),
]

# Extra name variants for news headline matching (headlines rarely use the
# ticker). Keys are symbols; values are lowercase phrases matched on word
# boundaries. The company name from NGX30_SEED is matched automatically, so
# only list *additional* forms here.
NEWS_ALIASES: dict[str, list[str]] = {
    "MTNN": ["mtn"],
    "GTCO": ["gtbank", "guaranty trust bank", "gt bank"],
    "UBA": ["uba"],
    "ACCESSCORP": ["access bank", "access holdings"],
    "FIRSTHOLDCO": ["first bank", "firstbank", "fbn holdings"],
    "STANBIC": ["stanbic ibtc"],
    "ETI": ["ecobank"],
    "WAPCO": ["lafarge"],
    "NB": ["nigerian breweries"],
    "TRANSCORP": ["transcorp"],
    "SEPLAT": ["seplat"],
    "NESTLE": ["nestle"],
}

# All thresholds the rule engines read. Stored values (set via /thresholds)
# override these defaults key by key; the *types* here also define how user
# input is coerced.
DEFAULT_THRESHOLDS: dict[str, float | int] = {
    # Technical
    "rsi_period": 14,
    "rsi_oversold": 30.0,
    "rsi_overbought": 70.0,
    "rsi_extreme_oversold": 20.0,
    "rsi_extreme_overbought": 80.0,
    "sma_fast": 20,
    "sma_slow": 50,
    "volume_lookback": 20,
    "volume_spike_ratio": 2.0,
    # Dividends
    "div_realtime_days": 3,      # ex-date within N days -> real-time alert...
    "div_min_yield_pct": 4.0,    # ...if the yield clears this bar
    "div_lookahead_days": 7,     # digest calendar window
    # Fundamentals screener
    "fund_max_pe": 10.0,
    "fund_min_market_cap_bn": 50.0,   # in billions of NGN
    "fund_min_div_yield_pct": 6.0,
    # News
    "news_dup_jaccard": 0.6,     # title similarity above this = same story
}
