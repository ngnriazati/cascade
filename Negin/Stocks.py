import os, re, time, math, textwrap
from datetime import datetime, timedelta, timezone
from urllib.parse import quote
import feedparser
import yfinance as yf
import pandas as pd

# =============== CONFIG ===============
# If you have a CSV with a column 'ticker', set CSV_PATH; otherwise we use DEFAULT_TICKERS
CSV_PATH = None  # e.g., r"C:\path\to\watchlist.csv"  (or leave None)

DEFAULT_TICKERS = [
    # Mega/large caps to always consider (edit freely)
    "AAPL","MSFT","NVDA","AMZN","GOOGL","META","TSLA","AVGO","BRK-B","LLY",
    "AMD","NFLX","CRM","ADBE","COST","PEP","KO","WMT","JPM","INTC",
    # Popular momentum names (edit)
    "SMCI","PLTR","ARM","SNOW","UBER","ABNB","SHOP","MELI","CELH","TSM",
    # Add more you care about…
]

CORE_PINNED = ["AAPL","MSFT","NVDA","AMZN","GOOGL","META","TSLA"]  # always eligible

TOP_N = 12                         # how many tickers to fetch news for
NEWS_PER_TICKER = 3                # headlines per ticker
MARKET = "US"                      # just affects Google News locale
GOOGLE_NEWS_BASE = "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"

# Boom potential thresholds (tune!)
RET_5D_MIN = 0.05                  # ≥ +5% over last 5 trading days
VOL_SPIKE_X = 1.5                  # volume spike vs 30d avg
RET_20D_MIN = 0.00                 # ≥ 0% over 20d (weak guard)
NEW_STOCK_DAYS = 60                # <60 trading days of price history = "new"

# =============== HELPERS ===============
def load_universe():
    if CSV_PATH and os.path.exists(CSV_PATH):
        df = pd.read_csv(CSV_PATH)
        tickers = [str(t).strip().upper() for t in df['ticker'].dropna().unique()]
        return list(dict.fromkeys(tickers))  # preserve order, dedupe
    return DEFAULT_TICKERS

def fetch_prices(tickers):
    # Pull ~90 trading days to compute 30d vol avg, 20d/5d returns
    period = "120d"
    interval = "1d"
    data = yf.download(tickers, period=period, interval=interval, auto_adjust=True, threads=True, progress=False)
    # yfinance returns multi-index cols if multiple tickers
    return data

def compute_signals(px):
    """
    Returns a dict[ticker] = {
        'ret_5d', 'ret_20d', 'vol_spike', 'trading_days', 'is_new', 'score'
    }
    """
    out = {}
    # normalize to per-ticker frames
    if isinstance(px.columns, pd.MultiIndex):
        tickers = px['Close'].columns
    else:
        tickers = [px['Close'].name]

    for t in tickers:
        try:
            close = px['Close'][t] if isinstance(px.columns, pd.MultiIndex) else px['Close']
            vol   = px['Volume'][t] if isinstance(px.columns, pd.MultiIndex) else px['Volume']
        except Exception:
            continue

        close = close.dropna()
        vol   = vol.dropna()

        trading_days = len(close)
        if trading_days < 10:
            continue

        ret_5d  = (close.iloc[-1] / close.iloc[-5] - 1.0) if trading_days >= 5 else float('nan')
        ret_20d = (close.iloc[-1] / close.iloc[-20] - 1.0) if trading_days >= 20 else float('nan')

        vol_30d_avg = vol.tail(30).mean() if trading_days >= 30 else vol.mean()
        vol_spike = (vol.iloc[-1] / vol_30d_avg) if vol_30d_avg and not math.isnan(vol_30d_avg) else 0.0

        is_new = trading_days < NEW_STOCK_DAYS

        # Simple score: momentum + volume + pinned bonus + new-stock bonus
        score = 0.0
        if not math.isnan(ret_5d)  and ret_5d  >= RET_5D_MIN:  score += 2.0
        if not math.isnan(ret_20d) and ret_20d >= RET_20D_MIN: score += 1.0
        if vol_spike >= VOL_SPIKE_X:                             score += 1.5
        if t in CORE_PINNED:                                     score += 0.5
        if is_new:                                               score += 1.0

        out[t] = {
            "ret_5d": ret_5d, "ret_20d": ret_20d,
            "vol_spike": vol_spike, "trading_days": trading_days,
            "is_new": is_new, "score": round(score, 3)
        }
    return out

def google_news_rss_for_ticker(t):
    # Query variants: exact ticker, company name fallback (we only have ticker here)
    q = quote(f'"{t}" stock OR "{t}" shares OR "{t}" earnings')
    return GOOGLE_NEWS_BASE.format(query=q)

def fetch_headlines(feed_url, max_items=3):
    d = feedparser.parse(feed_url)
    items = []
    for e in d.entries[:max_items]:
        title = e.get("title","").strip()
        link  = e.get("link","")
        summary = e.get("summary","")
        items.append((title, link, summary))
    return items

def fmt_pct(x):
    return "n/a" if x is None or math.isnan(x) else f"{x*100:+.1f}%"

def print_ticker_block(t, sig, headlines):
    flags = []
    if not math.isnan(sig['ret_5d']) and sig['ret_5d'] >= RET_5D_MIN:   flags.append("5d ↑")
    if not math.isnan(sig['ret_20d']) and sig['ret_20d'] >= 0:         flags.append("20d ↑")
    if sig['vol_spike'] >= VOL_SPIKE_X:                                 flags.append("Vol↑")
    if sig['is_new']:                                                   flags.append("NEW")

    print(f"{t}  |  Score: {sig['score']}  |  {', '.join(flags) if flags else '—'}")
    print(f"   5d: {fmt_pct(sig['ret_5d'])}   20d: {fmt_pct(sig['ret_20d'])}   Vol x30d: {sig['vol_spike']:.2f}")
    if not headlines:
        print("   (no recent headlines found)\n")
        return
    for i, (title, link, _) in enumerate(headlines, 1):
        print(f"   {i}. {title}")
        # print(f"      {link}")
    print()

# =============== MAIN ===============
def main():
    tickers = load_universe()
    if not tickers:
        print("No tickers found. Add some to DEFAULT_TICKERS or provide a CSV with a 'ticker' column.")
        return

    # Pull prices & compute signals
    px = fetch_prices(tickers)
    sigs = compute_signals(px)

    # Rank by score (descending) and pick top N, but always include “new stocks”
    scored = sorted(sigs.items(), key=lambda kv: kv[1]['score'], reverse=True)
    newies = [t for t, s in scored if s['is_new']]
    top = [t for t, _ in scored[:TOP_N]]

    # Merge + de-dupe, keep order (new stocks highlighted early)
    shortlist = list(dict.fromkeys(newies + top))[:TOP_N]

    ts = datetime.now().strftime("%Y-%m-%d")
    print(f"[{ts}] Shortlisted stocks (boom potential + new listings heuristic):\n")

    for t in shortlist:
        sig = sigs[t]
        feed = google_news_rss_for_ticker(t)
        news = fetch_headlines(feed, max_items=NEWS_PER_TICKER)
        print_ticker_block(t, sig, news)

if __name__ == "__main__":
    main()
