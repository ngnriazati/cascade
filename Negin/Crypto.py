import os, re, time, json, textwrap, requests, feedparser
from urllib.parse import urlparse
from datetime import datetime, timezone
from collections import Counter

# ====== CONFIG ======
TOP_N = 6
MAX_AGE_DAYS = 5
MIN_KEYWORD_MATCHES = 1  # require at least one coin/ticker hit
FALLBACK_SHOW = 3        # show top N by score if strict filter returns nothing

# Base coins you always care about
PINNED_COINS = [
    ("bitcoin",  "btc"),
    ("ethereum", "eth"),
    ("solana",   "sol"),
    ("cardano",  "ada"),
]

# Gainer selection thresholds (avoid microcaps / low-liquidity spikes)
MIN_MCAP_USD = 500_000_000     # ignore tiny caps
MIN_24H_PCT  = 8.0             # “booming” today
MAX_GAINERS  = 10              # cap dynamic coin list size

# News sources
RSS_FEEDS = [
    # Google News (broad crypto)
    "https://news.google.com/rss/search?q=cryptocurrency+OR+crypto&hl=en&gl=US&ceid=US:en",
    # Major crypto pubs
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://decrypt.co/feed",
    "https://news.bitcoin.com/feed/",
]

EXCLUDE_PATTERNS = ["newsletter", "price analysis"]
BLOCKLIST_DOMAINS = set()  # add any sites you dislike

# ====== HELPERS ======
def strip_html(s):
    return re.sub("<[^<]+?>", "", s or "").replace("&amp;", "&").replace("&nbsp;", " ")

def article_age_days(e):
    t = e.get("published_parsed") or e.get("updated_parsed")
    if not t:
        return 0
    dt = datetime.fromtimestamp(time.mktime(t), tz=timezone.utc)
    return (datetime.now(timezone.utc) - dt).days

def is_blocked(link):
    if not link:
        return True
    u = urlparse(link)
    combo = f"{u.netloc.lower()}{u.path.lower()}".strip("/")
    return any(b in combo for b in BLOCKLIST_DOMAINS)

def has_excluded_title(title):
    t = (title or "").lower()
    return any(p in t for p in EXCLUDE_PATTERNS)

def fetch_articles(feeds):
    items = []
    for f in feeds:
        d = feedparser.parse(f)
        for e in d.entries:
            items.append({
                "title": e.get("title","").strip(),
                "link": e.get("link",""),
                "summary": e.get("summary",""),
                "published": e.get("published",""),
                "published_parsed": e.get("published_parsed"),
                "updated_parsed": e.get("updated_parsed"),
            })
    return items

def summarize_for_terminal(it, hits, score, max_chars=500):
    title = it["title"]
    link  = it["link"]
    summary = textwrap.shorten(strip_html(it.get("summary","")), width=max_chars, placeholder="…")
    return f"""{title}
Matched: {", ".join(hits)}  |  Score: {score}

{summary}

Read more: {link}
"""

# ====== DYNAMIC COIN DISCOVERY (CoinGecko) ======
def fetch_top_gainers():
    """
    Returns a list of (name, symbol) for top 24h gainers that pass thresholds.
    Free endpoint, no API key required.
    """
    url = "https://api.coingecko.com/api/v3/coins/markets"
    params = {
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": 250,
        "page": 1,
        "price_change_percentage": "24h",
    }
    r = requests.get(url, params=params, timeout=20)
    r.raise_for_status()
    data = r.json()

    gainers = []
    for c in data:
        mc = c.get("market_cap") or 0
        ch = c.get("price_change_percentage_24h") or 0
        if mc >= MIN_MCAP_USD and ch >= MIN_24H_PCT:
            name = (c.get("name") or "").strip()
            sym  = (c.get("symbol") or "").upper()
            if name and sym:
                gainers.append((name, sym))
    # keep unique, top by 24h change if available
    # (data already sorted by mcap; we’ll just cap length)
    return gainers[:MAX_GAINERS]

# ====== KEYWORD WEIGHTS (built dynamically) ======
def build_keyword_weights():
    # base weights
    weights = {
        "bitcoin": 5, "btc": 4,
        "ethereum": 5, "eth": 4,
        "solana": 5, "sol": 4,
        "cardano": 5, "ada": 4,
        # context words
        "altcoin": 1, "layer-2": 1, "defi": 1, "etf": 2, "spot etf": 2, "staking": 1,
    }
    # add dynamic gainers (more weight so they bubble up)
    try:
        gainers = fetch_top_gainers()
    except Exception as e:
        print(f"[warn] CoinGecko gainers fetch failed: {e}")
        gainers = []

    if gainers:
        print("Dynamic gainers (boosted):", ", ".join([f"{n} ({s})" for n,s in gainers]))
    for name, sym in gainers:
        weights[name.lower()] = max(weights.get(name.lower(), 0), 6)
        weights[sym.lower()]  = max(weights.get(sym.lower(), 0), 5)

    return weights

# ====== MATCH/SCORING ======
def match_info(it, weights):
    title = (it["title"] or "")
    summ  = strip_html(it.get("summary", ""))
    text  = f"{title}\n{summ}".lower()
    hits = []
    score = 0
    for k, w in weights.items():
        if re.search(rf"\b{re.escape(k.lower())}\b", text):
            hits.append(k)
            score += w
    return score, hits

# ====== PIPELINE ======
def choose_top_filtered(items, weights, n=TOP_N):
    filtered, debug = [], []
    for it in items:
        reasons = []
        if not it.get("link"):
            reasons.append("no_link")
        if article_age_days(it) > MAX_AGE_DAYS:
            reasons.append("too_old")
        if is_blocked(it.get("link","")):
            reasons.append("blocklist")
        if has_excluded_title(it.get("title","")):
            reasons.append("excluded_title")

        score, hits = match_info(it, weights)
        if len(hits) < MIN_KEYWORD_MATCHES:
            reasons.append("no_keyword_hit")

        if reasons:
            debug.append((it.get("title","(no title)"), reasons, score, it.get("link","")))
        else:
            it["_score"] = score
            it["_hits"] = hits
            filtered.append(it)

    # dedupe by (title, link)
    seen, unique = set(), []
    for it in filtered:
        key = (it["title"], it["link"])
        if key not in seen:
            seen.add(key)
            unique.append(it)

    unique.sort(key=lambda x: x["_score"], reverse=True)
    return unique[:n], debug

def main():
    # Build weights (pinned + dynamic gainers)
    weights = build_keyword_weights()

    # Fetch and rank
    items = fetch_articles(RSS_FEEDS)
    picks, debug = choose_top_filtered(items, weights, n=TOP_N)

    ts = datetime.now().strftime("%Y-%m-%d")
    if picks:
        print(f"[{ts}] Top {len(picks)} crypto matches (with dynamic gainer boost):\n")
        for i, it in enumerate(picks, 1):
            print(f"--- Result {i} ---")
            print(summarize_for_terminal(it, it['_hits'], it['_score']))
            print()
    else:
        print("No strict matches today — showing fallback by score to help tuning.\n")
        # fallback
        scored = []
        for it in items:
            s, h = match_info(it, weights)
            it["_score"] = s; it["_hits"] = h
            scored.append(it)
        scored.sort(key=lambda x: x["_score"], reverse=True)
        for i, it in enumerate(scored[:FALLBACK_SHOW], 1):
            print(f"--- Fallback {i} ---")
            print(summarize_for_terminal(it, it.get('_hits', []), it.get('_score', 0)))
            print()

        # quick debug summary
        reasons = Counter(r for _, rs, *_ in debug for r in rs)
        if reasons:
            print("Debug – top exclusion reasons:", dict(reasons))

if __name__ == "__main__":
    main()
