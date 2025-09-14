import feedparser, textwrap, datetime as dt, re
# --- add these helpers ---
from urllib.parse import urlparse
from datetime import datetime, timezone
import time, re, textwrap

def strip_html(s):
    return re.sub("<[^<]+?>", "", s or "").replace("&amp;", "&").replace("&nbsp;", " ")

def article_age_days(e):
    # feedparser puts parsed time in 'published_parsed' if available
    t = e.get("published_parsed") or e.get("updated_parsed")
    if not t:
        return 0  # treat unknown as fresh (or return 999 to drop)
    dt = datetime.fromtimestamp(time.mktime(t), tz=timezone.utc)
    return (datetime.now(timezone.utc) - dt).days

def link_host_path(link):
    u = urlparse(link or "")
    return (u.netloc.lower(), u.path.lower())

def is_blocked(link):
    host, path = link_host_path(link)
    combo = f"{host}{path}".strip("/")
    return any(b in combo for b in BLOCKLIST_DOMAINS)

def has_excluded_title(title):
    t = (title or "").lower()
    return any(p in t for p in EXCLUDE_PATTERNS)


# --- scoring and explanation ---
def match_info(it):
    title = (it["title"] or "")
    summ  = strip_html(it.get("summary", ""))
    text  = f"{title}\n{summ}".lower()
    hits = [k for k in KEYWORDS if k.lower() in text]
    score = sum(KEYWORD_WEIGHTS[k] for k in hits)
    return score, hits

def summarize_for_terminal(it, hits, max_chars=500):
    title = it["title"]
    link  = it["link"]
    summary = textwrap.shorten(strip_html(it.get("summary","")), width=max_chars, placeholder="…")
    return f"""{title}
Matched: {", ".join(hits)}  |  Score: {sum(KEYWORD_WEIGHTS[h] for h in hits)}

{summary}

Read more: {link}
"""


# ====== CONFIG ======
RSS_FEEDS = [
    # Broad AI/ML news via Google News (UK locale)
    "https://news.google.com/rss/search?q=AI+OR+%22artificial+intelligence%22&hl=en-GB&gl=GB&ceid=GB:en",
    "https://news.google.com/rss/search?q=%22machine+learning%22+OR+ML+OR+%22deep+learning%22&hl=en-GB&gl=GB&ceid=GB:en",

    # Research firehose (arXiv)
    "https://export.arxiv.org/rss/cs.AI",
    "https://export.arxiv.org/rss/cs.LG",
    "https://export.arxiv.org/rss/stat.ML",
]

# Weighted keywords (tune as you like)
KEYWORD_WEIGHTS = {
    # core
    "AI": 2, "artificial intelligence": 2, "machine learning": 3, "ML": 2,
    "deep learning": 3, "neural network": 2, "transformer": 3, "diffusion": 3,
    "LLM": 4, "large language model": 4, "multimodal": 3,
    # topics / workflows
    "RAG": 3, "inference": 2, "fine-tune": 2, "pretrain": 2, "self-supervised": 2,
    "reinforcement learning": 2, "RL": 1, "alignment": 2,
    # stacks / tooling
    "PyTorch": 2, "TensorFlow": 1, "JAX": 1, "Hugging Face": 2, "vector database": 2,
    # industry signals
    "OpenAI": 3, "DeepMind": 3, "Anthropic": 3, "NVIDIA": 3, "Meta AI": 2, "Google AI": 2,
}
KEYWORDS = list(KEYWORD_WEIGHTS)

TOP_N = 5
MIN_KEYWORD_MATCHES = 1
MAX_AGE_DAYS = 7

# De-noising
BLOCKLIST_DOMAINS = {
    # add paths you find noisy (examples below are placeholders—keep or remove)
    "news.google.com/articles/",   # Google News aggregator detail pages (keep if you like)
}
EXCLUDE_PATTERNS = ["newsletter", "morning rounds", "opinion"]
# ====== HELPERS ======
def strip_html(s):
    return re.sub("<[^<]+?>", "", s or "").replace("&amp;", "&").replace("&nbsp;", " ")

def fetch_articles(feeds):
    items = []
    for f in feeds:
        d = feedparser.parse(f)
        for e in d.entries:
            items.append({
                "title": e.get("title", "").strip(),
                "link": e.get("link", ""),
                "summary": e.get("summary", ""),
                "published": e.get("published", ""),
            })
    return items

def score_item(it):
    title = (it["title"] or "").lower()
    summ  = (it["summary"] or "").lower()
    score = sum(k.lower() in title or k.lower() in summ for k in KEYWORDS)
    return score

def summarize(title, summary, link):
    base = f"{title}\n\n"
    clean = textwrap.shorten(strip_html(summary), width=500, placeholder="…")
    body = f"{clean}\n\nRead more: {link}"
    return base + body
# --- main selection logic (replace your main loop) ---
def choose_top_filtered(items, n=TOP_N):
    # filter
    filtered = []
    for it in items:
        if not it.get("link"):
            continue
        if article_age_days(it) > MAX_AGE_DAYS:
            continue
        if is_blocked(it["link"]):
            continue
        if has_excluded_title(it["title"]):
            continue

        score, hits = match_info(it)
        if len(hits) < MIN_KEYWORD_MATCHES:
            continue

        it["_score"] = score
        it["_hits"] = hits
        filtered.append(it)

    # rank
    filtered.sort(key=lambda x: x["_score"], reverse=True)
    return filtered[:n]

def main():
    items = fetch_articles(RSS_FEEDS)
    picks = choose_top_filtered(items, n=TOP_N)
    if not picks:
        print("No matching news found today based on your filters.")
        return

    ts = dt.datetime.now().strftime("%Y-%m-%d")
    print(f"[{ts}] Top {len(picks)} biotech/bioprocess matches:\n")
    for i, it in enumerate(picks, 1):
        print(f"--- Result {i} ---")
        print(summarize_for_terminal(it, it["_hits"]))
        print()



if __name__ == "__main__":
    main()


