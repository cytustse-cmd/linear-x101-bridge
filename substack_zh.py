#!/usr/bin/env python3
"""Substack -> 中文 RSS translator (runs on GitHub Actions every other day).
- Fetches the feeds in substack_feeds.txt, finds items not in substack_state.json.
- For each new item, opens a Capy thread on device `tokyo` with SubQ Savant; the agent
  writes the Chinese version to ~/rss-zh/done/<id>.html on the tokyo box.
- tokyo's own cron (build.py) turns done/ into Chinese RSS feeds.
"""
import json, os, re, sys, time, hashlib, html, urllib.request, urllib.error
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone, timedelta

CAPY = "https://api.capy.ai/api/v1"
PROJECT = os.environ.get("CAPY_PROJECT_ID", "project_01M8ZGR4ZM085ENQKNTR91TENH")
DEVICE = os.environ.get("CAPY_TOKYO_DEVICE_ID", "device_01M9M0F20NTJ5W1TZBCTQMGWWR")
MODEL = os.environ.get("ZH_MODEL", "custom/subq-savant-latest")
FALLBACK = os.environ.get("ZH_FALLBACK_MODEL", "particle/particle-1")  # free Capy model
STATE = "substack_state.json"
FEEDS = "substack_feeds.txt"
RECENT_DAYS = int(os.environ.get("RECENT_DAYS", "10"))
MAX_ITEMS = int(os.environ.get("ZH_MAX_ITEMS", "60"))
FIRST_RUN_DAYS = int(os.environ.get("ZH_FIRST_DAYS", "7"))
BACKFILL = os.environ.get("ZH_BACKFILL") == "1"
PARALLEL = int(os.environ.get("ZH_PARALLEL", "3"))
ONLY = os.environ.get("ZH_ONLY")  # optional: limit to N items (testing)
CNS = "{http://purl.org/rss/1.0/modules/content/}encoded"

def http(method, url, body=None, timeout=60, raw=False):
    h = {"content-type": "application/json", "user-agent": "Mozilla/5.0 substack-zh"}
    if "api.capy.ai" in url and os.environ.get("CAPY_API_KEY"):
        h["Authorization"] = "Bearer " + os.environ["CAPY_API_KEY"]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            t = r.read()
            if raw: return t
            t = t.decode()
            return json.loads(t) if t else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> {e.code}: {e.read().decode()[:300]}")

def load():
    try: return json.load(open(STATE))
    except Exception: return {"seen": {}, "pending": {}}

def save(s):
    json.dump(s, open(STATE, "w"), ensure_ascii=False, indent=1)

KEEP = r"p|h[1-6]|ul|ol|li|blockquote|em|strong|b|i|a|img|figure|figcaption|br|hr|pre|code|table|tr|td|th|sup|sub"
def simplify(h):
    h = re.sub(r"(?is)<(script|style|svg|button|form)\b.*?</\1>", "", h)
    h = re.sub(r"(?is)<div[^>]*class=\"[^\"]*(subscription-widget|button-wrapper|share|footnote-anchor)[^\"]*\".*?</div>", "", h)
    def tag(m):
        close, name, attrs = m.group(1), m.group(2).lower(), m.group(3) or ""
        if not re.fullmatch(KEEP, name): return ""
        if close: return f"</{name}>"
        keep = ""
        if name == "a":
            u = re.search(r'href="([^"]*)"', attrs); keep = f' href="{u.group(1)}"' if u else ""
        if name == "img":
            u = re.search(r'src="([^"]*)"', attrs); keep = f' src="{u.group(1)}"' if u else ""
        return f"<{name}{keep}>"
    h = re.sub(r"<(/?)([a-zA-Z0-9]+)([^>]*)>", tag, h)
    h = re.sub(r"<p>\s*</p>|<a[^>]*>\s*</a>", "", h)
    return re.sub(r"\n{3,}", "\n\n", h).strip()

def items():
    out = []
    for url in [l.strip() for l in open(FEEDS) if l.strip()]:
        try:
            root = ET.fromstring(http("GET", url, raw=True, timeout=40))
        except Exception as e:
            print("feed err", url, e); continue
        ch = root.find("channel")
        ftitle = ch.findtext("title") or url
        for it in ch.findall("item"):
            link = it.findtext("link") or ""
            guid = it.findtext("guid") or link
            try: dt = parsedate_to_datetime(it.findtext("pubDate"))
            except Exception: dt = datetime.now(timezone.utc)
            out.append({"id": hashlib.sha1(guid.encode()).hexdigest()[:16], "feed": url, "feed_title": ftitle,
                        "title": it.findtext("title") or "", "link": link, "date": dt.isoformat(),
                        "author": it.findtext("{http://purl.org/dc/elements/1.1/}creator") or "",
                        "html": it.findtext(CNS) or it.findtext("description") or ""})
    return out

def archive():
    """Every free post in each publication's archive (newest first), without bodies."""
    out = []
    for url in [l.strip() for l in open(FEEDS) if l.strip()]:
        base = url.rsplit("/feed", 1)[0]; cur = None; ftitle = base
        for _ in range(200):
            q = f"{base}/api/v1/archive?sort=new&limit=25" + (f"&cursor={cur}" if cur else "")
            try: d = http("GET", q, timeout=40)
            except Exception as e:
                print("archive err", base, str(e)[:120]); time.sleep(30)
                try: d = http("GET", q, timeout=40)
                except Exception: break
            ps = d.get("posts", []) if isinstance(d, dict) else d
            for p in ps:
                if p.get("audience") != "everyone" or p.get("type") not in ("newsletter", "thread", None): continue
                link = p.get("canonical_url") or f"{base}/p/{p['slug']}"
                pb = (p.get("publishedBylines") or [{}])
                out.append({"id": hashlib.sha1(link.encode()).hexdigest()[:16], "feed": url, "feed_title": "",
                            "title": p.get("title") or "", "link": link, "date": p.get("post_date"), "slug": p["slug"],
                            "base": base, "author": (pb[0] or {}).get("name", ""), "html": None})
            cur = d.get("nextCursor") if isinstance(d, dict) else None
            time.sleep(2)
            if not ps or not cur: break
    for i in out:
        try: datetime.fromisoformat(i["date"].replace("Z", "+00:00"))
        except Exception: i["date"] = datetime.now(timezone.utc).isoformat()
        i["date"] = i["date"].replace("Z", "+00:00")
    return out

def fill_body(it):
    if it.get("html") is None:
        d = http("GET", f"{it['base']}/api/v1/posts/{it['slug']}", timeout=40)
        it["html"] = d.get("body_html") or ""
        it["feed_title"] = (d.get("publication") or {}).get("name") or it["author"] or it["base"]
        time.sleep(1)
    return it

PROMPT = """把下面这篇 Substack 文章完整翻译成简体中文（不是摘要，逐段全文翻译，语气自然、像中文母语作者写的；人名地名首次出现时括注原文；保留所有 HTML 标签、链接和图片，只翻译文字）。

完成后用 shell 把结果写入文件 ~/rss-zh/done/{id}.html （目录不存在就 mkdir -p），文件内容严格按这个格式：
第一行原样写：<!--META {meta}-->
第二行：<h1>中文标题</h1>
之后：翻译好的正文 HTML。
写完用 `wc -c ~/rss-zh/done/{id}.html` 确认文件不为空，然后只回复一个词：DONE。不要做别的事，不要改其他文件。

原文标题：{title}
原文正文 HTML：
{body}
"""

def start(it):
    fill_body(it)
    if len(re.sub("<[^>]+>", "", it["html"])) < 200: raise RuntimeError("empty body")
    meta = json.dumps({k: it[k] for k in ("id", "feed", "feed_title", "title", "link", "date", "author")}, ensure_ascii=False)
    msg = PROMPT.format(id=it["id"], meta=meta, title=it["title"], body=simplify(it["html"]))
    t = http("POST", CAPY + "/threads", {"requestId": "zh-" + it["id"] + "-" + str(int(time.time())), "projectId": PROJECT,
             "title": ("译 " + it["title"])[:120], "message": msg, "model": {"modelId": it.get("model") or MODEL},
             "device": {"deviceId": DEVICE, "workspace": {"kind": "worktree"}}}, timeout=120)
    return t["id"]

def status(tid):
    th = http("GET", f"{CAPY}/threads/{tid}")
    return th["status"], th.get("queuedAt")

def main():
    s = load()
    s.setdefault("pending", {})
    allit = archive() if BACKFILL else items()
    cutoff = datetime.now(timezone.utc) - timedelta(days=36500 if BACKFILL else RECENT_DAYS)
    new = [i for i in allit if s["seen"].get(i["id"]) in (None, "skipped-old")]
    new = [i for i in new if BACKFILL or datetime.fromisoformat(i["date"]) >= cutoff]
    seen_ids = set(); new = [i for i in new if not (i["id"] in seen_ids or seen_ids.add(i["id"]))]
    new.sort(key=lambda i: datetime.fromisoformat(i["date"]), reverse=True)
    new = new[:(int(ONLY) if ONLY else MAX_ITEMS)]
    print(f"{len(allit)} items, {len(new)} to translate")
    queue, running, done = list(new), {}, 0
    t0 = time.time(); BUDGET = int(os.environ.get("ZH_BUDGET_MIN", "300")) * 60
    while queue or running:
        if time.time() - t0 > BUDGET: queue = []
        while queue and len(running) < PARALLEL:
            it = queue.pop(0)
            try:
                running[start(it)] = it; print("start", it["id"], it["title"][:60])
            except Exception as e:
                print("start err", it["id"], e); s["seen"][it["id"]] = "start-error"
        time.sleep(20)
        for tid, it in list(running.items()):
            try: st, q = status(tid)
            except Exception as e: print("status err", e); continue
            if st == "failed" and not q and not it.get("model") and FALLBACK:
                it["model"] = FALLBACK; queue.insert(0, it); del running[tid]
                print("retry with", FALLBACK, it["id"]); continue
            if st in ("idle", "waiting", "failed") and not q:
                s["seen"][it["id"]] = "ok" if st != "failed" else "failed"
                print(st, it["id"], f"https://capy.ai/thread/{tid}")
                del running[tid]; done += 1; save(s)
    # keep state small: forget ids that no longer appear in feeds
    save(s)
    print("done", done)

if __name__ == "__main__":
    main()
