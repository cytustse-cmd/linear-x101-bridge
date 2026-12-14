#!/usr/bin/env python3
"""Linear <-> Capy (x101) bridge, run by GitHub Actions. Keys come from repo secrets.
Trigger: Linear issue with label "x101" or "tokyo" (not completed/canceled); the label picks the Capy device.
- New issue  -> wake x101, ensure capy dock, create Capy thread on device, comment link.
- Thread finished with new assistant reply -> post reply as Linear comment.
- New human comment on issue -> forward to the Capy thread.
"""
import json, os, sys, time, uuid, urllib.request, urllib.error

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
CAPY = "https://api.capy.ai/api/v1"
PROJECT = os.environ["CAPY_PROJECT_ID"]
# label -> Capy device. x101 sleeps (InstaBox) and needs waking; tokyo is always on.
ROUTES = {
    "x101": {"device": os.environ["CAPY_DEVICE_ID"], "wake": True},
    "tokyo": {"device": os.environ.get("CAPY_TOKYO_DEVICE_ID", "device_01M9M0F20NTJ5W1TZBCTQMGWWR"), "wake": False},
}
MODEL = os.environ.get("BRIDGE_MODEL", "meta/muse-ember-1.1-free")
BOX = "https://api.instabox.sh/v1/machines/" + os.environ["INSTABOX_MACHINE_ID"]
MARK = "🤖 "  # prefix on bridge-posted comments ("🤖 x101" / "🤖 tokyo")

def auth(url):
    if "api.linear.app" in url: return {"Authorization": os.environ["LINEAR_API_KEY"]}
    if "api.capy.ai" in url: return {"Authorization": "Bearer " + os.environ["CAPY_API_KEY"]}
    if "api.instabox.sh" in url: return {"X-API-Key": os.environ["INSTABOX_API_KEY"]}
    return {}

def http(method, url, body=None, headers=None, timeout=60):
    h = {"content-type": "application/json", "user-agent": "linear-x101-bridge"}
    h.update(auth(url))
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            t = r.read().decode()
            return json.loads(t) if t else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> {e.code}: {e.read().decode()[:400]}")

def gql(q, v=None):
    r = http("POST", "https://api.linear.app/graphql", {"query": q, "variables": v or {}})
    if r.get("errors"):
        raise RuntimeError(json.dumps(r["errors"])[:400])
    return r["data"]

def load():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"issues": {}}

def save(s):
    json.dump(s, open(STATE, "w"), ensure_ascii=False, indent=1)

def wake_x101():
    for i in range(3):
        try:
            r = http("POST", BOX + "/exec", {"cmd": 'tmux has-session -t capy 2>/dev/null || tmux new -d -s capy "$HOME/.capy/bin/capy dock"; echo ok'},
                     {"Idempotency-Key": str(uuid.uuid4())}, timeout=180)
            if "ok" in r.get("stdout", ""):
                time.sleep(5)
                return True
        except Exception as e:
            print("wake err", e)
            try:
                http("POST", BOX + "/resume", {}, {"Idempotency-Key": str(uuid.uuid4())}, timeout=120)
            except Exception as e2:
                print("resume err", e2)
            time.sleep(20)
    return False

def comment(issue_id, text, route="x101"):
    for i in range(0, len(text), 60000):
        gql("mutation($i:String!,$b:String!){commentCreate(input:{issueId:$i,body:$b}){success}}",
            {"i": issue_id, "b": MARK + route + "\n\n" + text[i:i + 60000]})

ISSUES_Q = """query($l:String!){issues(first:50, filter:{labels:{name:{eqIgnoreCase:$l}}, state:{type:{nin:["completed","canceled"]}}}){
 nodes{ id identifier title url description
  comments(first:100){ nodes{ id body createdAt user{ isMe name } } } } } }"""

def main():
    s = load()
    issues, got = [], set()
    for lab in ROUTES:
        for it in gql(ISSUES_Q, {"l": lab})["issues"]["nodes"]:
            if it["id"] not in got:
                got.add(it["id"]); it["_route"] = lab; issues.append(it)
    woke = False
    for it in issues:
        st = s["issues"].get(it["id"])
        route = (st or {}).get("route") or it["_route"]
        R = ROUTES[route]
        human = [c for c in it["comments"]["nodes"] if not c["body"].startswith(MARK)]
        human.sort(key=lambda c: c["createdAt"])
        if not st:
            if R["wake"] and not woke:
                woke = wake_x101()
            msg = (f"Linear issue {it['identifier']}: {it['title']}\n{it['url']}\n\n{it.get('description') or ''}\n\n"
                   + "".join(f"\n[comment] {c['body']}\n" for c in human)
                   + ("\n\n转写规则：中文音频/播客一律用 x101 上的 `pod-zh <音频URL或路径> <输出.txt>`（Qwen3-ASR-1.7B）；英文或其他语言用 /data/opt/cohere-asr（Cohere Transcribe 2）。" if route == "x101" else "")
                   + "\n\n完成后，最后一条回复请用中文直接给出完整结果（包括完整文稿/分析正文，不要只给文件路径），这条回复会被原样贴回 Linear。需要我补充信息时直接提问。")
            t = http("POST", CAPY + "/threads", {"requestId": "lin-" + it["id"], "projectId": PROJECT,
                     "title": f"{it['identifier']} {it['title']}"[:120], "message": msg,
                     "model": {"modelId": MODEL},
                     "device": {"deviceId": R["device"], "workspace": {"kind": "worktree"}}})
            s["issues"][it["id"]] = {"thread": t["id"], "ident": it["identifier"], "posted": [], "route": route,
                                      "seen": [c["id"] for c in human]}
            comment(it["id"], f"{route} 已接单，正在处理。Capy 线程：https://capy.ai/thread/{t['id']}", route)
            save(s)
            continue
        # forward new human comments
        new = [c for c in human if c["id"] not in st["seen"]]
        if new:
            if R["wake"] and not woke:
                woke = wake_x101()
            http("POST", f"{CAPY}/threads/{st['thread']}/message", {"text": "\n\n".join(c["body"] for c in new), "model": {"modelId": MODEL}, "clientKey": "lc-" + new[-1]["id"][:60]})
            st["seen"] += [c["id"] for c in new]
            save(s)
            continue
        th = http("GET", f"{CAPY}/threads/{st['thread']}")
        msgs, cur = [], None
        for _ in range(50):  # messages API pages oldest-first; follow "after" cursor
            r = http("GET", f"{CAPY}/threads/{st['thread']}/messages?limit=100" + (f"&after={cur}" if cur else ""))
            msgs += r.get("items", [])
            nxt = r.get("cursor")
            if not nxt or nxt == cur or not r.get("items"):
                break
            cur = nxt
        if th["status"] in ("idle", "waiting", "failed") and not th.get("queuedAt"):
            outs = [m for m in msgs if m.get("source") == "assistant" and m["id"] not in st["posted"]]
            last_user = max([i for i, m in enumerate(msgs) if m.get("source") == "user"], default=-1)
            outs = [m for m in outs if msgs.index(m) > last_user]
            if outs:
                final = outs[-1]
                body = final.get("text") or ""
                if th["status"] == "failed":
                    body = f"⚠️ {route} 线程失败：\n" + body
                comment(it["id"], body or "(空回复)", route)
                st["posted"] += [m["id"] for m in outs]
                save(s)
    print("tracked:", ", ".join(v["ident"] for v in s["issues"].values()))

if __name__ == "__main__":
    main()
