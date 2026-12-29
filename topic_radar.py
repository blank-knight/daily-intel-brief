import dib_config as _dibcfg  # 公开版配置层:环境变量>.env>默认值
# -*- coding: utf-8 -*-
"""选题雷达:小红书/抖音内容热点线(12-10 设计决策加入早报)。

三线定位:
  情报线(知乎/GitHub/HN…) = AI 世界发生了什么
  雷达线(小红书/抖音需求帖) = 谁在喊要买什么
  选题线(本模块)           = 什么内容正在爆 → 打法A内容日更的弹药

数据源(TikHub,均带互动数):
  - 抖音综合搜索 v2(POST,keyword+最多点赞+近一周):business_data[].data.aweme_info.statistics
  - 小红书 search_notes(GET,同雷达链):interact_info(赞/藏/评)
  - 小红书 创作者热点灵感流(官方创作热点,通道恢复即接入)

纪律:
  - 单源失败降级:某平台 400/超时只记失败不炸整报(12-10 实锤 xhs 通道整段挂过)
  - PII 红线:作者昵称/头像一概不取不存
  - 成本:6词×2平台 ≈ $0.1/天
"""
import json
import time
import urllib.request
import urllib.parse as _uparse
from pathlib import Path

ROOT = Path(__file__).parent
DB = ROOT / "leads.sqlite"


def save_picks(picks: list[dict]) -> None:
    """12-12 设计决策:今日选题落库(当日覆盖写),驱动 /topics 选题驾驶舱页。
    失败降级不炸早报管线——库写不进只是驾驶舱没数据,选题照常进早报。"""
    import sqlite3
    day = time.strftime("%Y-%m-%d")
    con = sqlite3.connect(DB, timeout=30)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=8000")
        con.execute("""CREATE TABLE IF NOT EXISTS topic_picks(
            day TEXT, rank INTEGER, platform TEXT, word TEXT, title TEXT, url TEXT,
            digg INTEGER, collect INTEGER, comment INTEGER, views INTEGER,
            angle TEXT, hook_type TEXT, hook TEXT, PRIMARY KEY(day, rank))""")
        con.execute("""CREATE TABLE IF NOT EXISTS topic_meta(
            day TEXT PRIMARY KEY, medians TEXT, voice TEXT, ts TEXT)""")
        con.execute("DELETE FROM topic_picks WHERE day=?", (day,))
        for r, e in enumerate(picks, 1):
            con.execute("INSERT INTO topic_picks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (day, r, e.get("platform"), e.get("word"), (e.get("title") or "")[:80],
                         e.get("url"), int(e.get("digg") or 0), int(e.get("collect") or 0),
                         int(e.get("comment") or 0), int(e.get("views") or 0),
                         (e.get("angle") or "")[:200], (e.get("hook_type") or "")[:8],
                         (e.get("hook") or "")[:70]))
        con.execute("INSERT OR REPLACE INTO topic_meta VALUES(?,?,?,?)",
                    (day, json.dumps(MEDIANS, ensure_ascii=False),
                     json.dumps(VOICE, ensure_ascii=False), time.strftime("%H:%M")))
        con.commit()
    finally:
        con.close()
BASE = "https://api.tikhub.io"
UA = "Mozilla/5.0"

# 选题词池:内容向(区别于雷达需求向词池),按赛道定位随时调
TOPIC_WORDS = [w.strip() for w in _dibcfg.cfg("TOPIC_WORDS", "AI工具,AI教程,AI变现,AI营销").split(",") if w.strip()]
# 海外线词池(12-10 设计决策:推特质量高干货前沿,必进选题雷达)
TW_TOPIC_WORDS = [w.strip() for w in _dibcfg.cfg("TW_TOPIC_WORDS", "AI marketing,AI agents,AI automation").split(",") if w.strip()]

# 模块态(每日 cron 单进程用后即弃,渲染函数直接读):judge() 写中位数,enrich() 写四象限声浪
MEDIANS: dict = {}
VOICE: dict = {}


def _plat_medians(entries: list) -> dict:
    """各平台互动量中位数(12-12 A案,抄爆款选题蒸馏方法论:中位数抗单条爆款带歪统计)。"""
    import statistics
    by: dict = {}
    for e in entries:
        if e.get("platform") == "推特":
            v = (e.get("digg") or 0) + (e.get("comment") or 0)
        else:
            v = (e.get("digg") or 0) + (e.get("collect") or 0) + (e.get("comment") or 0)
        by.setdefault(e["platform"], []).append(int(v or 0))
    return {p: int(statistics.median(vs)) for p, vs in by.items() if vs}


def _today_words(n: int = 3) -> list[str]:
    """词池轮换制(12-10 方案A设计决策):每天只跑 n=3 词,两天转完一轮,日成本 $0.12→$0.06。
    热点持续期≥48h,隔天扫不漏猛料。轮换索引按天序号,全词池无死角覆盖。"""
    from datetime import date
    d = date.today().toordinal()
    return [TOPIC_WORDS[(d * n + i) % len(TOPIC_WORDS)] for i in range(n)]


def _key() -> str:
    p = ROOT / "tikhub.key"
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def _get(path: str, params: dict) -> dict:
    url = f"{BASE}{path}?" + "&".join(f"{k}={_uparse.quote(str(v))}" for k, v in params.items())
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {_key()}",
                                               "User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(f"{BASE}{path}", data=json.dumps(body).encode(),
                                 method="POST", headers={"Authorization": f"Bearer {_key()}",
                                                         "User-Agent": UA,
                                                         "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


_MONID_CLI = _dibcfg.cfg("MONID_CLI", "monid")


def _monid(endpoint: str, body: dict) -> dict:
    """Monid 主通道(12-29 选题线切离 TikHub):everyinfra 付费端点,--wait 等异步完成落盘。
    实测价:抖音搜索$0.0083/小红书搜索$0.0056/抖音评论$0.0006 每次调用;--save 可查单次 cost。"""
    import subprocess, json as _json, tempfile, os
    f = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    f.close()
    try:
        subprocess.run([_MONID_CLI, "run", "-p", "everyinfra", "-e", endpoint,
                        "-i", _json.dumps(body), "-w", "90", "-o", f.name],
                       capture_output=True, timeout=150, check=True)
        return _json.load(open(f.name, encoding="utf-8"))
    finally:
        try:
            os.unlink(f.name)
        except OSError:
            pass


def _fmt_num(n) -> str:
    """1368 → '1368'; 13680 → '1.4万'"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return "0"
    return f"{n/10000:.1f}万" if n >= 10000 else str(n)


_BILI: dict = {}

def _bili_h() -> dict:
    """B站免费指纹(buvid):finger/spi官方接口领取,进程内缓存。"""
    if "h" not in _BILI:
        h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "Chrome/131.0.0.0 Safari/537.36", "Referer": "https://www.bilibili.com"}
        d = json.loads(urllib.request.urlopen(urllib.request.Request(
            "https://api.bilibili.com/x/frontend/finger/spi", headers=h), timeout=10).read())
        h["Cookie"] = f"buvid3={d['data']['b_3']}; buvid4={d['data']['b_4']}"
        _BILI["h"] = h
    return _BILI["h"]


def _bili_get(url: str) -> dict:
    return json.loads(urllib.request.urlopen(
        urllib.request.Request(url, headers=_bili_h()), timeout=12).read())


BILI_AI_KW = ("AI", "GPT", "人工智能", "大模型", "机器学习", "深度学习", "算法", "编程", "程序",
              "Claude", "豆包", "DeepSeek", "智能体", "Agent", "提示词", "神经网络", "数字人", "开源")


def collect_bilibili() -> tuple[list[dict], list[str]]:
    """B站免费源(12-13 新增需求免费平台):免key免签名国内直连,零成本。
    路线=榜单(知识区rid=36+全站rid=0)+全站热门,AI关键词过滤;
    搜索API有WAF挑战页(412/HTML验证),实测过不去,弃——榜单本就是"上过热榜"的高门槛信号。
    互动口径:赞=like 藏=favorite 评=reply,与抖音同字段语义;aid留给enrich拉热评。"""
    fails, out, seen = [], [], set()
    feeds = [
        ("知识区热榜", "https://api.bilibili.com/x/web-interface/ranking/v2?rid=36&type=all"),
        ("全站热榜", "https://api.bilibili.com/x/web-interface/ranking/v2?rid=0&type=all"),
        ("全站热门", "https://api.bilibili.com/x/web-interface/popular?ps=20&pn=1"),
    ]
    for word, url in feeds:
        try:
            d = _bili_get(url)
            for v in (d.get("data") or {}).get("list") or []:
                bvid, t = v.get("bvid"), (v.get("title") or "").strip()
                if not bvid or bvid in seen or not t:
                    continue
                if not any(k in t for k in BILI_AI_KW):
                    continue
                st = v.get("stat") or {}
                seen.add(bvid)
                out.append({"platform": "B站", "word": word, "title": t[:80],
                            "url": f"https://www.bilibili.com/video/{bvid}",
                            "digg": st.get("like"), "collect": st.get("favorite"),
                            "comment": st.get("reply"), "views": st.get("view"),
                            "aid": v.get("aid")})
            time.sleep(0.8)
        except Exception as ex:
            fails.append(f"B站:{word} {type(ex).__name__} {str(ex)[:60]}")
    return out, fails


def collect() -> tuple[list[dict], list[str]]:
    """两平台×当日轮换词采集,返回 (条目, 失败清单)。条目:{platform,word,title,digg,comment,collect,url}"""
    # 当日缓存(12-13 账单教训):成功跑过一次,当天重跑直接读库零API零计费
    from l1_intel import day_cache_get, day_cache_put
    cached = day_cache_get("topic_radar")
    if cached is not None:
        return cached, []
    out, failed = [], []
    words = _today_words()  # 12-10 方案A:3词/天轮换
    # ── 抖音:Monid 主通道(12-29),TikHub 备用 ──
    for w in words:
        got: list[dict] = []
        try:
            d = _monid("/douyin/search", {"keyword": w})
            got = [{"platform": "抖音", "word": w, "title": (ai.get("text") or "").strip()[:80],
                    "digg": ai.get("like_count"), "comment": ai.get("comment_count"),
                    "collect": ai.get("collect_count"), "url": ai.get("url")}
                   for ai in (d.get("results") or [])
                   if (ai.get("text") or "").strip() and ai.get("id")]
        except Exception:
            pass
        if not got:  # 备用通道:TikHub(余额$0.92 挂着,Monid 失败才烧)
            try:
                d = _post("/api/v1/douyin/search/fetch_general_search_v2",
                          {"keyword": w, "sort_type": "1", "publish_time": "7"})
                for e in (d.get("data") or {}).get("business_data") or []:
                    ai = (e.get("data") or {}).get("aweme_info") or {}
                    st = ai.get("statistics") or {}
                    title = (ai.get("desc") or "").strip()
                    aid = ai.get("aweme_id")
                    if title and aid:
                        got.append({"platform": "抖音", "word": w, "title": title[:80],
                                    "digg": st.get("digg_count"), "comment": st.get("comment_count"),
                                    "collect": st.get("collect_count"),
                                    "url": f"https://www.douyin.com/video/{aid}"})
            except Exception as ex:
                failed.append(f"抖音:{w} {type(ex).__name__} {str(ex)[:60]}")
        out.extend(got)
        time.sleep(1)
    # ── B站:免费源(12-13),免key免代理,失败只降级 ──
    bili, bfails = collect_bilibili()
    out.extend(bili)
    failed.extend(bfails)
    # ── 小红书:Monid 主通道(12-29),TikHub 备用;失败只降级 ──
    for w in words:
        got: list[dict] = []
        try:
            d = _monid("/xiaohongshu/search", {"keyword": w})
            for n in d.get("results") or []:
                nid, title = n.get("id"), (n.get("title") or n.get("text") or "").strip()
                if not nid or not title:
                    continue
                got.append({"platform": "小红书", "word": w, "title": title[:80],
                            "digg": int(n.get("like_count") or 0), "comment": int(n.get("comment_count") or 0),
                            "collect": int(n.get("collect_count") or 0),
                            "url": n.get("url") or f"https://www.xiaohongshu.com/explore/{nid}"})
        except Exception:
            pass
        if not got:  # 备用通道:TikHub
            try:
                d = _get("/api/v1/xiaohongshu/app_v2/search_notes",
                         {"keyword": w, "page": 1, "sort_type": "time_descending"})
                inner = (d.get("data") or {}).get("data") or {}
                for it in inner.get("items") or inner.get("notes") or []:
                    n = it.get("note") or it
                    nid = n.get("note_id") or n.get("id")
                    title = (n.get("display_title") or n.get("title") or "").strip()
                    if not nid or not title:
                        continue
                    inter = n.get("interact_info") or {}
                    def _n(k):
                        v = inter.get(k) or 0
                        return int(str(v).replace("万", "0000")) if "万" in str(v) else int(v or 0)
                    got.append({"platform": "小红书", "word": w, "title": title[:80],
                                "digg": _n("liked_count"), "comment": _n("comment_count"),
                                "collect": _n("collected_count"),
                                "url": f"https://www.xiaohongshu.com/explore/{nid}"})
            except Exception as ex:
                failed.append(f"小红书:{w} {type(ex).__name__} {str(ex)[:60]}")
        out.extend(got)
        time.sleep(1)
    # ── 推特搜索线已砍(12-13 账单实锤 $1.40/9天=37%总耗):fetch_search_timeline $0.02/次是全场最贵端点,
    #    中文平台热度已够用;恢复=加回 TW_TOPIC_WORDS 循环(fetch_search_timeline, keyword/count=20) ──
    if False:
        for w in TW_TOPIC_WORDS:
            try:
                d = _get("/api/v1/twitter/web/fetch_search_timeline",
                         {"keyword": w, "count": 20})
                for t in ((d.get("data") or {}).get("timeline") or []):
                    txt = (t.get("text") or "").strip().replace("\n", " ")
                    tid, sn = t.get("tweet_id"), t.get("screen_name")
                    if not txt or not tid or not sn:
                        continue
                    fav, rep = int(t.get("favorites") or 0), int(t.get("replies") or 0)
                    try:
                        views = int(t.get("views") or 0)
                    except (TypeError, ValueError):
                        views = 0
                    # 互动率=(赞+回)/浏览——防"浏览高但没人真互动"的假热(12-10 用户质疑点赞数后加)
                    eng_rate = (fav + rep) / views if views else 0
                    out.append({"platform": "推特", "word": w, "title": f"@{sn}: {txt}"[:80],
                                "digg": fav, "comment": rep, "collect": 0,
                                "views": views, "eng_rate": round(eng_rate, 4),
                                "url": f"https://x.com/{sn}/status/{tid}"})
                time.sleep(1)
            except Exception as ex:
                failed.append(f"推特:{w} {type(ex).__name__} {str(ex)[:60]}")
    # 分平台排序再截断:跨平台互动量级不可比(抖音几万赞 vs 推特几百赞是同级热度),
    # 各平台留 Top 15 进池,LLM 在同平台内比较(12-10 修:旧版全局排序会把推特全沉底)
    by_plat: dict[str, list] = {}
    for e in out:
        by_plat.setdefault(e["platform"], []).append(e)
    merged = []
    for plat, lst in by_plat.items():
        if plat == "推特":
            # 推特双指标:互动量×0.5 + 互动率×50000 加权(互动率 0.01≈高热)
            lst.sort(key=lambda x: (x["digg"] + x["comment"]) * 0.5 + x["eng_rate"] * 50000, reverse=True)
        else:
            lst.sort(key=lambda x: (x["digg"] or 0) + (x["collect"] or 0) + (x["comment"] or 0), reverse=True)
        merged.extend(lst[:15])
    day_cache_put("topic_radar", merged)  # 只缓存成功结果;全失败不写,下次可重试
    return merged, failed


def judge(entries: list[dict]) -> list[dict]:
    """LLM 从真实热门条目挑 5 个选题,人话文风(12-10 设计决策:完整通顺句,禁'盯')。"""
    if not entries:
        return []
    from intel_daily import _chat  # 懒加载避免环
    pool = entries[:45]
    global MEDIANS
    MEDIANS = _plat_medians(entries)
    def _meta(e):
        if e.get("platform") == "推特":
            return f"赞{_fmt_num(e['digg'])} 回{_fmt_num(e['comment'])} 看{_fmt_num(e.get('views'))} 互动率{e.get('eng_rate', 0):.1%}"
        return f"赞{_fmt_num(e['digg'])} 藏{_fmt_num(e['collect'])} 评{_fmt_num(e['comment'])}"
    listing = "\n".join(
        f"{i+1}. [{e['platform']}·{e['word']}] {e['title']} ({_meta(e)})"
        for i, e in enumerate(pool))
    med_line = " / ".join(f"{p}≈{_fmt_num(v)}" for p, v in MEDIANS.items()) or "无(仅单条)"
    prompt = f"""以下是今日抖音/小红书/B站/推特上真实的热门内容(各平台内部已按热度排好序;B站的赞/藏/评=点赞/收藏/评论,与抖音同口径):
{listing}

今日各平台互动中位数: {med_line}

你是内容选题参谋,服务对象:做"AI商业化营销"账号的创业者(打法A:内容获客)。从上面挑 5 个最值得跟进的选题。
**热点判断标准(12-10 设计决策后强化;12-12 加入中位数锚)**:
- 互动量和互动率组合判断,不要只看绝对赞数——不同平台量级不可比:抖音几万赞≈推特几百赞≈同级热度,在同平台内比较
- 互动率=互动/浏览,高的才是"真热"(看了愿意动手的);浏览高互动低的假热不要
- 互动量显著高于本平台中位数(≥2倍)的是上升期真热;只有中位数附近的只是常规,不优先
- 推特内容质量高且前沿,海外信号值得优先关注(可以提前 3~5 天抄结构到国内平台,时差红利)
输出 JSON 数组,每项: {{"idx": 编号, "angle": "一句话选题角度——完整通顺的中文句,主谓宾齐全,说清这条内容为什么值得跟进、我们的账号可以切什么角度", "hook_type": "开头类型:冲突/提问/结论/对白 四选一", "hook": "用这条选题的实际内容写一句可直接开拍的视频开头,15到35字,口语化,是说话不是标题,别用书面腔"}}
要求:
- 只准引用列表里真实存在的编号,不许编;hook 必须紧扣该条目的具体内容,不许写成放哪条都能用的万能句
- angle 写人话,像跟同事说话,禁止"盯"字开头、禁止黑话填空腔
- 优先互动量高+与 AI 商业化/获客/营销强相关的条目
- 只输出 JSON 数组,不要别的文字"""
    import re as _re
    raw = _chat(prompt)
    m = _re.search(r"\[.*\]", raw, _re.S)
    if not m:
        return []
    try:
        picks = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for p in picks:
        i = int(p.get("idx", 0)) - 1
        if 0 <= i < len(pool):
            e = dict(pool[i])
            e["angle"] = (p.get("angle") or "").strip()[:120]
            e["hook_type"] = (p.get("hook_type") or "").strip()[:8]
            e["hook"] = (p.get("hook") or "").strip()[:70]
            out.append(e)
    return out[:5]


def enrich(picks: list[dict], max_calls: int = 3) -> list[dict]:
    """12-12 A案(设计决策,抄爆款选题蒸馏方法论):入选选题拉抖音热评喂 LLM 四象限归类。
    成本纪律:只拉抖音评论($0.001/条,≤3次=≤$0.003/天;小红书$0.01/条砍掉,12-12实测空响应);
    原话不存昵称(PII);全链 try-degrade——声浪失败选题照出,VOICE 留空时渲染兑底,禁空盒子。"""
    global VOICE
    # 当日缓存:VOICE 当天拉过直接复用,重跑不再调评论API
    from l1_intel import day_cache_get, day_cache_put
    _v = day_cache_get("topic_enrich_voice")
    if _v is not None:
        VOICE = dict(_v) if isinstance(_v, dict) else {}
        return picks
    VOICE = {}
    if not picks:
        return picks
    quotes: list[str] = []
    used = 0
    for e in picks:
        if used >= max_calls:
            continue
        plat = e.get("platform")
        if plat == "B站" and e.get("aid"):
            # B站热评:免费API免key(12-13),只取评论文本不取昵称(PII红线同抖音)
            try:
                d = _bili_get(f"https://api.bilibili.com/x/v2/reply?type=1&oid={e['aid']}&sort=2&ps=8")
                cmts = (d.get("data") or {}).get("replies") or []
                qs = [(str((c.get("content") or {}).get("message") or "").strip()[:30], int(c.get("like") or 0))
                      for c in cmts
                      if len(str((c.get("content") or {}).get("message") or "").strip()) >= 4]
                qs.sort(key=lambda x: x[1], reverse=True)
                quotes.extend(f"{q}({lk}赞)" for q, lk in qs[:6])
                used += 1
            except Exception:
                pass
            time.sleep(1)
            continue
        if plat != "抖音":
            continue
        aid = str(e.get("url") or "").rsplit("/", 1)[-1]
        if not aid.isdigit():
            continue
        qs: list = []
        try:  # Monid 主通道(12-29,$0.0006/次):url 直取
            d = _monid("/douyin/comments", {"url": e["url"], "limit": 20})
            qs = [(str(c.get("text") or "").strip()[:30], int(c.get("like_count") or 0))
                  for c in (d.get("results") or [])
                  if (c.get("text") or "").strip() and len(str(c.get("text") or "").strip()) >= 4]
        except Exception:
            qs = []
        if not qs:  # 备用通道:TikHub
            try:
                d = _get("/api/v1/douyin/web/fetch_video_comments", {"aweme_id": aid, "count": 20})
                qs = [(str(c.get("text") or "").strip()[:30], int(c.get("digg_count") or 0))
                      for c in (d.get("data") or {}).get("comments") or []
                      if (c.get("text") or "").strip() and len(str(c.get("text") or "").strip()) >= 4]
            except Exception:
                continue
        if qs:
            qs.sort(key=lambda x: x[1], reverse=True)
            quotes.extend(f"{q}({lk}赞)" for q, lk in qs[:6])
            used += 1
        time.sleep(1)
    if not quotes:
        return picks
    from intel_daily import _chat
    import re as _re
    raw_list = "\n".join(f"{i+1}. {q}" for i, q in enumerate(quotes[:16]))
    prompt = f"""下面是今日抖音/B站爆款视频评论区抓到的真实热评(已按赞数排序):
{raw_list}

把每条评论归入四类之一:提问 / 抱怨 / 求推荐 / 想要更多。观众原话必须原样保留。
输出 JSON 对象,四个键都是数组,每项是原话(不超过30字):
{{"提问":["…"],"抱怨":["…"],"求推荐":["…"],"想要更多":["…"]}}
规则:只准用上面列表里的原话,一条不许编;归不进任何类的直接丢弃;只输出JSON,不要别的文字"""
    for _ in range(2):  # 三段式:生成/重试/兑底(VOICE留空,渲染兜底行)
        try:
            raw = _chat(prompt)
            m = _re.search(r"\{.*\}", raw, _re.S)
            if not m:
                raise ValueError("no json")
            v = json.loads(m.group(0))
            VOICE = {k: [str(x)[:30] for x in (v.get(k) or [])][:2]
                     for k in ("提问", "抱怨", "求推荐", "想要更多")}
            VOICE = {k: vs for k, vs in VOICE.items() if vs}
            break
        except Exception:
            time.sleep(3)
    try:
        day_cache_put("topic_enrich_voice", VOICE)
    except Exception:
        pass
    return picks


def render_html(picks: list[dict], failed: list[str]) -> str:
    """早报"选题雷达"板块 HTML(空数据画灰桩,零数据日不空板块)。"""
    def _meta(e):
        if e.get("platform") == "推特":
            return f"赞{_fmt_num(e['digg'])} 回{_fmt_num(e['comment'])} 看{_fmt_num(e.get('views'))} 互动率{e.get('eng_rate', 0):.1%}"
        return f"赞{_fmt_num(e['digg'])} 藏{_fmt_num(e['collect'])} 评{_fmt_num(e['comment'])}"
    rows = "".join(
        f'<div class="item"><a class="t" href="{e["url"]}" target="_blank">{_esc(e["title"])}</a>'
        f'<p class="w">{_esc(e["angle"])}</p>'
        + (f'<p class="w">▸ 开头({_esc(e["hook_type"])}):{_esc(e["hook"])}</p>' if e.get("hook") else '')
        + f'<div class="m"><span>{e["platform"]}·{e["word"]}</span>'
        f'<span>{_meta(e)}</span>'
        f'<a class="src" href="{e["url"]}" target="_blank">原文 ↗</a></div></div>'
        for e in picks)
    if not rows:
        note = "今日无数据" + (f"(部分源失败:{_esc('; '.join(failed[:2]))})" if failed else "")
        rows = f'<div class="item"><p class="w">{note}——选题线恢复后自动补位</p></div>'
    voice_html = ""
    if VOICE:
        seg = "".join(f'<span>{_esc(k)}:{_esc(" / ".join(v))}</span>' for k, v in VOICE.items())
        voice_html = f'<p class="w">评论区声浪(观众原话): {seg}</p>'
    elif picks and any(e.get("platform") == "抖音" for e in picks):
        voice_html = '<p class="w">评论区声浪: 今日热评归类失败,明日自动恢复——选题不受影响</p>'
    med_html = ""
    if MEDIANS and picks:
        med_html = '<p class="w">互动中位数:' + _esc(" / ".join(f"{p}≈{_fmt_num(v)}" for p, v in MEDIANS.items())) + "——显著高于中位数者为真热。</p>"
    return (f'<details class="sec" id="sTp"><summary>选题雷达 · 内容热点 · {len(picks)} 个选题</summary>'
            f'<div class="topics">{rows}</div>'
            f'{voice_html}{med_html}'
            f'<p class="w">内容热点线:抖音/小红书/推特正在爆的选题+开头写法,给打法A日更供弹药。不同平台互动量级不同,同平台内比热度。</p></details>')


def render_text(picks: list[dict]) -> str:
    if not picks:
        return "🎯 选题雷达:今日无数据"
    lines = ["🎯 选题雷达(抖音/小红书/推特内容热点):"]
    for e in picks:
        m = (f"赞{_fmt_num(e['digg'])} 看{_fmt_num(e.get('views'))} 互动率{e.get('eng_rate', 0):.1%}"
             if e.get("platform") == "推特" else f"赞{_fmt_num(e['digg'])}")
        lines.append(f"  {e['title'][:40]} [{e['platform']} {m}] {e['angle'][:60]}")
        if e.get("hook"):
            lines.append(f"    开头({e['hook_type']}): {e['hook']}")
    if VOICE:
        lines.append("  评论区声浪: " + " ".join(f"{k}「{v[0]}」" for k, v in VOICE.items() if v))
    if MEDIANS:
        lines.append("  (互动中位数:" + " / ".join(f"{p}≈{_fmt_num(v)}" for p, v in MEDIANS.items()) + ",显著高者为真热)")
    return "\n".join(lines)


def _esc(s: str) -> str:
    import html
    return html.escape(str(s or ""), quote=True)


if __name__ == "__main__":
    entries, failed = collect()
    print(f"采集: {len(entries)} 条 | 失败: {'; '.join(failed) if failed else '无'}")
    picks = judge(entries)
    enrich(picks)
    print(f"中位数: {MEDIANS}")
    print(f"声浪: {VOICE}")
    for e in picks:
        print(f"· [{e['platform']}·{e['word']}] {e['title'][:50]}")
        print(f"  赞{_fmt_num(e['digg'])} 藏{_fmt_num(e['collect'])} 评{_fmt_num(e['comment'])} | {e['angle']}")
        if e.get("hook"):
            print(f"  开头({e['hook_type']}): {e['hook']}")
