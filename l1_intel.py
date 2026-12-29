import dib_config as _dibcfg  # 公开版配置层:环境变量>.env>默认值
"""l1_intel.py — AI 情报采集器(获客雷达·耳 v2:热点情报)
数据源(全免费,12-06 实测可用):
  1. B站热门榜(官方 API)
  2. 知乎热榜(官方 API)
  3. GitHub trending(HTML 解析)
  4. Hacker News 首页(官方 Algolia API)
落库 intel_items 表,按 url 去重;失败单源容忍(不拖垮整轮)。
"""
import re
import sqlite3
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
DB = "leads.sqlite"
UA = {"User-Agent": "Mozilla/5.0"}  # 实测:B站拦完整Chrome UA无cookie,朴素UA全通


def _get(url: str, timeout: int = 15) -> str:
    import gzip
    last = None
    for _ in range(2):  # 大页面断流重试一次(12-07 github trending 500KB读一半)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding", "") == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", errors="ignore")
        except Exception as e:
            last = e
    raise last or RuntimeError(f"unreachable: {url}")


def bilibili_hot() -> list[dict]:
    """B站改定向搜索:热榜0/37全是娱乐废料(12-06验尸),TikHub关键词搜索近7天AI视频,计费~几分钱/天"""
    import json
    import time as _t
    key = (ROOT / "tikhub.key").read_text().strip()
    import urllib.request
    week = int(_t.time()) - 7 * 86400
    req = urllib.request.Request(
        f"https://api.tikhub.io/api/v1/bilibili/web/fetch_general_search?keyword=AI%E5%A4%A7%E6%A8%A1%E5%9E%8B&order=pubtime&page=1&page_size=10&pubtime_begin_s={week}",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0"})
    d = json.loads(urllib.request.urlopen(req, timeout=60).read())
    items = ((d.get("data") or {}).get("data") or {}).get("result") or []
    out = []
    for v in items:
        t = re.sub(r"<[^>]+>", "", v.get("title", ""))
        if t:
            out.append({"source": "bilibili", "title": t[:150],
                        "url": v.get("arcurl") or f"https://www.bilibili.com/video/{v.get('bvid', '')}",
                        "meta": f"AI搜索·{v.get('play', '?')}播放"})
    return out


def zhihu_hot() -> list[dict]:
    d = __import__("json").loads(_get("https://api.zhihu.com/topstory/hot-list?limit=30"))
    return [{"source": "zhihu", "title": it["target"]["title"],
             "url": f"https://www.zhihu.com/question/{it['target']['id']}",
             "meta": f"热度{it.get('detail_text','?')}"} for it in d["data"]]


def github_trending() -> list[dict]:
    html = _get("https://github.com/trending?since=daily")
    # 仓库名+描述+星数一起抓:裸名字没上下文,LLM没法判(12-07复盘:github 18/0全冤死)
    blocks = re.findall(r'<h2 class="h3 lh-condensed".*?href="/([^"/]+/[^"/]+)".*?</h2>.*?<p class="col-9[^"]*">\s*(.*?)\s*</p>.*?(\d[\d,]*)\s+stars?\s+today', html, re.S)
    out = []
    for repo, desc, stars in blocks[:25]:
        desc = re.sub(r"<[^>]+>", "", desc)[:80]
        out.append({"source": "github", "title": f"GitHub: {repo} — {desc} (今日+{stars}星)",
                    "url": f"https://github.com/{repo}", "meta": "trending"})
    return out


def hackernews() -> list[dict]:
    d = __import__("json").loads(_get("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=20"))
    out = [{"source": "hn", "title": h["title"],
            "url": h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
            "meta": f"{h.get('points','?')}分{h.get('num_comments','?')}评"} for h in d["hits"]]
    # 关键词定向:近期AI热帖(赞>20,含不上首页的圈内热帖),首页榜盖不住的长尾
    try:
        d2 = __import__("json").loads(_get(
            "https://hn.algolia.com/api/v1/search_by_date?query=AI&tags=story&numericFilters=points%3E20&hitsPerPage=12"))
        out += [{"source": "hn", "title": h["title"],
                 "url": h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                 "meta": f"AI搜索·{h.get('points','?')}分"} for h in d2["hits"]]
    except Exception:
        pass
    return out


def _rss(xml: str, atom: bool = False) -> list[dict]:
    if atom:
        pairs = re.findall(r"<entry>.*?<title[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\])?</title>.*?<link[^>]*href=\"(.*?)\"", xml, re.S)
    else:
        pairs = re.findall(r"<item>\s*<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]?)?</title>.*?<link>(.*?)</link>", xml, re.S)
    return pairs


def qbitai() -> list[dict]:
    pairs = _rss(_get("https://www.qbitai.com/feed"))
    return [{"source": "qbitai", "title": t.strip(), "url": u.strip(), "meta": "量子位"} for t, u in pairs[:20]]


def simonw() -> list[dict]:
    pairs = _rss(_get("https://simonwillison.net/atom/everything/"), atom=True)
    return [{"source": "sw", "title": t.strip(), "url": u.strip(), "meta": "Simon Willison"} for t, u in pairs[:15]]


def lilianw() -> list[dict]:
    xml = _get("https://lilianweng.github.io/index.xml")
    pairs = _rss(xml)
    return [{"source": "lw", "title": t.strip(), "url": u.strip(), "meta": "Lilian Weng"} for t, u in pairs[:8]]


def hf_papers() -> list[dict]:
    import json
    d = json.loads(_get("https://huggingface.co/api/daily_papers"))
    out = []
    for p in d[:15]:
        pid = p["paper"]["id"]
        out.append({"source": "hf", "title": p["paper"]["title"],
                    "url": f"https://huggingface.co/papers/{pid}",
                    "meta": f"论文{p.get('paper',{}).get('upvotes','?')}赞"})
    return out


def buzzing() -> list[dict]:
    import json
    raw = _get("https://www.buzzing.cc/feed.json", timeout=60)
    d = json.loads(raw)
    items = sorted(d.get("items", []), key=lambda i: -(i.get("_score") or 0))[:40]
    return [{"source": "buzzing", "title": i.get("title", "")[:200], "url": i.get("url", ""),
             "meta": f"{i.get('_site_identifier', '?')}·热度{i.get('_score', '?')}"} for i in items]


def _clean_url(u: str) -> str:
    """还原跳转链接真身:Bing apiclick 双编码还原成文章原址;medium去RSS跟踪参数;剥CDATA壳(12-29:36kr等RSS的link漏壳进正文)"""
    from urllib.parse import urlparse, parse_qs, unquote
    u = re.sub(r"^<!\[CDATA\[|\]\]>$", "", (u or "").strip())
    u = u.replace("&amp;", "&")  # RSS混入的HTML实体还原,否则apiclick还原解析不到url参数
    if "apiclick" in u or "/news/apiclick" in u:
        q = parse_qs(urlparse(u).query)
        real = q.get("url", [None])[0]
        if real:
            return unquote(real)
    if "medium.com" in u and "source=" in u:
        return u.split("?source=")[0].split("?utm_")[0]
    return u


def medium_ai() -> list[dict]:
    pairs = _rss(_get("https://medium.com/feed/tag/artificial-intelligence"))
    return [{"source": "medium", "title": t.strip(), "url": _clean_url(u.strip()), "meta": "Medium"} for t, u in pairs[:15]]


TW_KOLS = ["karpathy", "AndrewYNg", "ylecun", "DrJimFan", "swyxio", "dotey", "op7418"]  # 公开人物公开推文,商业情报必需
# 用户指定KOL(12-10 拍板):推文全量保留不过 L2 筛,独立专栏展示——"肯定都是很有用的"
TW_USER_KOLS = ["Lonely_MH", "gengdaJ", "yangyi", "ChainEpic", "Pluvio9yte", "rionaifantasy"]


def x_kols() -> list[dict]:
    import json as _json
    key = (ROOT / "tikhub.key").read_text().strip()
    out = []
    for sn in TW_KOLS:
        try:
            req = urllib.request.Request(
                f"https://api.tikhub.io/api/v1/twitter/web/fetch_user_post_tweet?screen_name={sn}",
                headers={"Authorization": f"Bearer {key}",
                         "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131"})
            d = _json.loads(urllib.request.urlopen(req, timeout=60).read())
            for t in ((d.get("data") or {}).get("timeline") or [])[:4]:
                txt = (t.get("text") or "").strip().replace("\n", " ")
                if txt:
                    out.append({"source": "x", "title": f"@{sn}: {txt[:150]}",
                                "url": f"https://x.com/{sn}/status/{t.get('tweet_id','')}",
                                "meta": f"推文·{t.get('views','?')}浏览"})
        except Exception:
            continue
        time.sleep(2)
    return out


def x_user_kols() -> list[dict]:
    """书签专栏(12-26 拍板:KOL专栏改为「我的X书签新增」):读 vault x-bookmarks/items/
    近24h 新落的全文档案(书签巡检 cron 9:15 抓全的成品,零额外请求零计费),
    解析档案头部(作者/@handle/标题/分类/原文链接),source='xkol' 落库,
    复用「不过 L2 筛+独立成栏」管道。时间序:早报9:00 报昨日9:15 抓的书签,自然错位一天。"""
    import re as _re
    vdir = Path(_dibcfg.cfg("VAULT_BOOKMARKS", ""))  # 书签专栏=可选插件:配置了才启用
    if not vdir.exists():
        return []
    out, now = [], time.time()
    for p in sorted(vdir.glob("*.md")):
        try:
            if now - p.stat().st_mtime > 172800:          # 48h 滚动窗口(12-29:早报09:04读昨日09:27档案仅余37min边缘,24h太紧;URL唯一约束防重复入库)
                continue
            head = p.read_text(errors="replace")[:800]
            first = head.split("\n", 1)[0]
            # 12-29 双格式兼容:新档头「# 作者：标题」(handle在**作者**行),老档头「# 作者 @handle：标题」
            m_new = _re.match(r"#\s*(.+?)：(.+)", first)
            m_old = _re.match(r"#\s*(.+?)\s+@(\w+)：(.+)", first)
            if m_old:
                author, handle, title = m_old.group(1).strip(), m_old.group(2), m_old.group(3).strip()
            elif m_new:
                author, title = m_new.group(1).strip(), m_new.group(2).strip()
                mh = _re.search(r"\*\*作者\*\*：.*?@(\w+)", head)
                handle = mh.group(1) if mh else author[:12]
            else:
                continue
            mc = _re.search(r"\*\*分类\*\*：(.+)", head)
            mu = _re.search(r"\*\*原文\*\*：(\S+)", head)
            cat = mc.group(1).strip() if mc else ""
            url = mu.group(1).strip() if mu else ""
            if not url:
                continue
            out.append({"source": "xkol", "title": f"@{handle}: {title[:150]}",
                        "url": url, "meta": f"{author}收藏·{cat}"})
        except Exception:
            continue
    return out


def verge_ai() -> list[dict]:
    pairs = _rss(_get("https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", timeout=30), atom=True)
    return [{"source": "verge", "title": t.strip(), "url": u.strip(), "meta": "TheVerge AI"} for t, u in pairs[:10]]


def deepmind() -> list[dict]:
    pairs = _rss(_get("https://deepmind.google/blog/rss.xml", timeout=30))  # 实为RSS2非atom
    return [{"source": "dm", "title": t.strip(), "url": u.strip(), "meta": "DeepMind官方"} for t, u in pairs[:8]]


def openai_news() -> list[dict]:
    pairs = _rss(_get("https://openai.com/news/rss.xml", timeout=45))
    return [{"source": "openai", "title": t.strip(), "url": u.strip(), "meta": "OpenAI官方"} for t, u in pairs[:15]]


def kr36() -> list[dict]:
    pairs = _rss(_get("https://www.36kr.com/feed"))
    return [{"source": "36kr", "title": t.strip(), "url": u.strip(), "meta": "36氪"} for t, u in pairs[:15]]


_MONID_CLI = _dibcfg.cfg("MONID_CLI", "monid")  # Monid CLI(可选,PATH 里叫 monid 即免配)


def _monid_free(endpoint: str, body: dict) -> list[dict]:
    """Monid 免费层公共调用(12-26 接入):subprocess 调 CLI(key 已 monid keys add 配置)。
    限额 50次/时·200次/天(三平台共享),本管线日耗 2 次无压力;空结果 404 时抛错走 collect 单次重试。"""
    import subprocess, json as _json, tempfile, os
    f = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    f.close()
    try:
        r = subprocess.run([_MONID_CLI, "run", "-p", "sft", "-e", endpoint,
                            "-i", _json.dumps(body), "-o", f.name],
                           capture_output=True, timeout=120, check=True)
        d = _json.load(open(f.name, encoding="utf-8"))
        return d if isinstance(d, list) else (d.get("posts") or d.get("videos") or d.get("results") or [])
    finally:
        try:
            os.unlink(f.name)
        except OSError:
            pass


def monid_reddit() -> list[dict]:
    """Reddit 搜索(12-26 拍板接入,X源移除后的海外一手讨论补充):AI工具向,周榜按热度。"""
    posts = _monid_free("/free/reddit/search",
                        {"query": "AI tools", "sort": "top", "postedWithin": "this-week"})
    out = []
    for p in posts:
        t = (p.get("title") or "").strip()
        u = (p.get("url") or "").strip()
        if t and u:
            out.append({"source": "reddit", "title": t[:200], "url": u,
                        "meta": f"r/{p.get('subreddit')}·{p.get('likes')}赞{p.get('comments')}评"})
    return out[:15]


def monid_youtube() -> list[dict]:
    """YouTube 搜索(12-26 接入):AI营销工具向,头部频道视频进漏斗(L2 分类后进早报)。"""
    vids = _monid_free("/free/youtube/search", {"query": "AI tools marketing"})
    out = []
    for v in vids:
        t = (v.get("title") or "").strip()
        u = (v.get("url") or "").strip()
        ch = (v.get("channel") or {}).get("name", "?")
        if t and u:
            out.append({"source": "youtube", "title": t[:200], "url": u,
                        "meta": f"{ch}·{v.get('views')}播放"})
    return out[:10]


def bing_news() -> list[dict]:
    # 关键词搜索:固定底仓"AI大模型" + 用户关注词(最多3个)联动
    import sqlite3
    from urllib.parse import quote as _quote
    try:
        c = sqlite3.connect(DB)
        kws = [r[0] for r in c.execute("SELECT kw FROM intel_kw LIMIT 3")]
        c.close()
    except Exception:
        kws = []
    queries = ["AI大模型"] + [k for k in kws if k and k != "AI大模型"]
    out, seen = [], set()
    for q in queries:
        try:
            pairs = _rss(_get(f"https://www.bing.com/news/search?q={_quote(q)}&format=rss", timeout=25))
        except Exception:
            continue
        for t, u in pairs:
            t = t.strip()
            if t and t not in seen:
                seen.add(t)
                out.append({"source": "bsearch", "title": t[:200], "url": _clean_url(u.strip()),
                            "meta": f"搜索·{q}"})
        time.sleep(1)
    return out[:20]


def zai_news() -> list[dict]:
    """实时AI新闻搜索(12-10 新增需求:把'当天AI新闻'能力并入早报,与日常对话用的
    web_search 同一 zai MCP 通道)。关键坑:查询词必须带当月日期锚定——裸搜
    'AI最新动态'只回泛目录页,2026-12-10 实测;每词一次 MCP 调用(免费额度内)。"""
    import json as _json
    key = _dibcfg.cfg("GLM_API_KEY", "")
    if not key:
        return []
    base = "https://open.bigmodel.cn/api/mcp/web_search_prime/mcp"
    hdr = {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
           "Accept": "application/json, text/event-stream"}

    def rpc(method: str, params: dict, sid: str | None = None):
        h = dict(hdr)
        if sid:
            h["Mcp-Session-Id"] = sid
        req = urllib.request.Request(base, data=_json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(), headers=h)
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode()
            sid2 = r.headers.get("Mcp-Session-Id")
        for line in raw.split("\n"):
            if line.startswith("data:"):
                try:
                    return _json.loads(line[5:]), sid2
                except Exception:
                    pass
        return {}, sid2

    # MCP 硬规矩:必须先 initialize 握手拿会话 ID,否则 -401 假鉴权错
    _, sid = rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                "clientInfo": {"name": "leadgen-intel", "version": "1"}})
    if not sid:
        return []
    # 12-11 锚词月级改日级(用户实锤"速览跟昨天一样":月内每天搜,返回的都是
    # 当月最热旧闻)——今/昨各锚1路,覆盖48h窗口
    _d = datetime.now()
    d1 = _d.strftime("%Y年%m月%d日")
    d2 = (_d.fromordinal(_d.toordinal() - 1)).strftime("%Y年%m月%d日")
    # 4路查询:今/昨各1路通用+1路海外厂商+1路热点;实测每词10条结果约7-9条是google.com/goto
    # 坏链(400页,refer仅序号无真身),真链每词仅2-3条——多词扩量是唯一解
    queries = [f"AI 大模型 最新发布 {d1}", f"AI Agent 智能体 新闻 {d2}",
               f"OpenAI 谷歌 Anthropic 发布 {d1}", f"AI 人工智能 热点新闻 {d1}"]
    out, seen = [], set()
    global _ZAI_RAW_CACHE
    _ZAI_RAW_CACHE = []  # 完整摘要缓存(速览专用,zai_raw读)
    for q in queries:
        try:
            res, _ = rpc("tools/call", {"name": "web_search_prime", "arguments": {
                "search_query": q, "location": "cn", "content_size": "high",
                "search_recency_filter": "oneWeek"}}, sid)
        except Exception:
            continue
        txt = ((res.get("result", {}).get("content") or [{}])[0]).get("text", "")
        try:
            items = _json.loads(txt)
            if isinstance(items, str):
                items = _json.loads(items)
            if isinstance(items, dict):
                items = items.get("search_result") or []
        except Exception:
            items = []
        for it in items:
            t = (it.get("title") or "").strip()
            u = (it.get("link") or it.get("url") or "").strip()
            if not t or not u or t in seen:
                continue
            if "google.com/goto" in u:  # 包装跳转链,protobuf token解不出真身,点不动=坏链,弃
                continue
            seen.add(t)
            full_content = (it.get("content") or "").strip().replace("\n", " ")
            _ZAI_RAW_CACHE.append({"title": t[:200], "url": u, "content": full_content[:400]})
            snip = full_content[:150]
            out.append({"source": "zsearch", "title": t[:200], "url": u,
                        "meta": f"搜索·{snip}"})
        time.sleep(1)
    return out[:20]


# 12-10 设计决策:B站全链退役——视频是内容发布不是需求/情报信号,up主也无法直接触达
# (雷达链 l1_tikhub 12-09 已删;情报链此处删源;l2_intel 查询层再排除存量)
_ZAI_RAW_CACHE: list = []  # zai_news每次采集填:完整摘要缓存,速览专用


def zai_raw() -> list[dict]:
    """速览专用:现场跑一轮zai搜索,返回完整摘要(≤400字/条,含goto过滤+同题去重)——
    分析师简报的信息密度靠原料,截断的库存meta撑不起成文(12-10设计决策:要'模型层:
    国产三连发'这种带数字的成文叙述,不要标题链接堆,不要链接)"""
    zai_news()  # 跑采集,顺手填 _ZAI_RAW_CACHE
    return list(_ZAI_RAW_CACHE)


# ── TikHub 当日缓存(12-13 账单教训):计费源当天拉过直接读库,重跑不重扣 ──
_PAID_SOURCES = set()  # 12-26 拍板:X源整体移除(TikHub计费线停,过闸率仅~11%且与免费源重叠;书签=用户手动精选核心信源);xkol书签档案源零计费保留

def _day(d=None):
    from datetime import date as _date
    return (d or _date.today()).isoformat()

def day_cache_get(source: str):
    """命中返回 list(可能为空),未命中返回 None(失败不写缓存,下次重跑可重试)"""
    import json as _json
    conn = sqlite3.connect(DB)
    try:
        row = conn.execute("SELECT payload FROM tikhub_day_cache WHERE source=? AND d=?",
                           (source, _day())).fetchone()
        return _json.loads(row[0]) if row else None
    except Exception:
        return None
    finally:
        conn.close()

def day_cache_put(source: str, items: list):
    import json as _json
    try:
        conn = sqlite3.connect(DB)
        conn.execute("""CREATE TABLE IF NOT EXISTS tikhub_day_cache (
            source TEXT, d TEXT, payload TEXT, PRIMARY KEY(source, d))""")
        conn.execute("INSERT OR REPLACE INTO tikhub_day_cache VALUES (?,?,?)",
                     (source, _day(), _json.dumps(items, ensure_ascii=False)))
        conn.commit(); conn.close()
    except Exception:
        pass  # 缓存失败不影响主流程

SOURCES = {"zhihu": zhihu_hot, "github": github_trending, "hn": hackernews,
           "qbitai": qbitai, "sw": simonw, "lw": lilianw, "hf": hf_papers,
           "buzzing": buzzing, "medium": medium_ai, "xkol": x_user_kols,
           "verge": verge_ai, "dm": deepmind, "openai": openai_news, "36kr": kr36,
           "bsearch": bing_news, "zsearch": zai_news,
           "reddit": monid_reddit, "youtube": monid_youtube}


def ensure_table(conn: sqlite3.Connection):
    conn.execute("""CREATE TABLE IF NOT EXISTS intel_items (
        id INTEGER PRIMARY KEY, source TEXT, title TEXT, url TEXT UNIQUE,
        meta TEXT, first_seen TEXT)""")


def collect(only: list[str] | None = None) -> tuple[int, list[str]]:
    conn = sqlite3.connect(DB)
    ensure_table(conn)
    imported, failed = 0, []
    for name, fn in SOURCES.items():
        if only and name not in only:
            continue
        if name in _PAID_SOURCES:
            cached = day_cache_get(name)
            if cached is not None:
                now = datetime.now().isoformat(timespec="seconds")
                for it in cached:  # 当日已拉过:读库不重扣(12-13 账单教训,早报重跑曾致KOL重复计费4倍)
                    try:
                        conn.execute("INSERT INTO intel_items(source,title,url,meta,first_seen) VALUES(?,?,?,?,?)",
                                     (it["source"], it["title"][:200], it["url"], it["meta"][:80], now))
                        imported += 1
                    except sqlite3.IntegrityError:
                        pass  # 去重
                continue
        try:
            try:
                items = fn()
            except Exception:
                time.sleep(3)
                items = fn()  # 单次重试:实测偶发瞬时抖动
            if name in _PAID_SOURCES:
                conn.commit()  # 放写锁:否则本源缓存写入撞主连接未提交事务,database is locked 被静默吞(12-13实测xkol永不缓存)
                day_cache_put(name, items)
            now = datetime.now().isoformat(timespec="seconds")
            for it in items:
                try:
                    conn.execute("INSERT INTO intel_items(source,title,url,meta,first_seen) VALUES(?,?,?,?,?)",
                                 (it["source"], it["title"][:200], it["url"], it["meta"][:80], now))
                    imported += 1
                except sqlite3.IntegrityError:
                    pass  # 去重
        except Exception as e:
            failed.append(f"{name}: {type(e).__name__} {str(e)[:80]}")
        time.sleep(1)  # 温和节流
    conn.commit()
    conn.close()
    return imported, failed


if __name__ == "__main__":
    only = sys.argv[1].split(",") if len(sys.argv) > 1 else None
    imp, fail = collect(only)
    print(f"采集完成: 新增 {imp} 条" + (f" | 失败: {'; '.join(fail)}" if fail else " | 全源健康"))
