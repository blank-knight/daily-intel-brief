"""l2_intel.py — 情报筛选(耳 v2)
把当日 intel_items 喂给 LLM,筛出 AI 相关+带商业化信号的条目。
输出: [{title, source, cat, why}]  cat ∈ 热点/产品/机会
纪律:只喂聚合标题列表,LLM 不数数(12-06 教训:原始数据会让它数错)。
"""
import json
import re
import sqlite3
from datetime import date

from classifier import _pick_provider

# ---- 硬闸(模块级):主词表硬编码 + 动态词表 gate_extra_words.txt(抽检反馈环写入) ----
# AI 专属源豁免集(12-07):天生100%AI,标题常不带AI字样,跳过硬闸直进LLM
AI_NATIVE = {"qbitai", "openai", "dm", "verge", "hf", "sw", "lw", "medium", "x", "zsearch"}  # zsearch=zai实时AI新闻搜索,按构造即AI密度,标题未必带AI词(如"信通院发布12月榜单")
_GATE_EXTRA = __import__("pathlib").Path(__file__).parent / "gate_extra_words.txt"
_GATE_CAP = 100  # 动态词表封顶,防抽检误判污染滚雪球
# 敏感词黑名单(12-06):地缘政治会触发内容红线把整批400,对商业情报也无价值
_GATE_DROP = re.compile(r"入侵|战争|袭击|导弹|军事|间谍|情报机构")


def _gate_regex() -> "re.Pattern":
    """词边界用ASCII环视:防Gaia/detail误匹配,且不杀中文邻接(\b会把中文算词字符,'曝Claude'中间无边界,12-06实测全灭)。
    模型名/厂商名(12-08拍板A):Qwen4-35B发布曾因标题无AI字样被冤杀,Buzzing这类混合源必须认得出模型名新闻。
    动态词表(gate_extra_words.txt)由 gate_audit() 抽检反馈环维护,每轮调用现读现合成。"""
    base = (r"(?<![a-zA-Z])AI(?![a-zA-Z])|人工智能|大模型|LLM|GPT|Claude|OpenAI|Anthropic|Gemini|"
            r"DeepSeek|Mistral|智能体|机器人|数字人|AIGC|(?<![a-zA-Z])[Aa]gents?(?![a-zA-Z])|"
            r"机器学习|深度学习|多模态|开源.{0,6}模型|"
            r"(?<![a-zA-Z])(Qwen|Llama|Grok|Kimi|Sora|GLM|Copilot|ChatGPT|Perplexity|"
            r"Midjourney|Stable.?Diffusion)(?![a-zA-Z])|"
            r"通义|文心|千问|豆包|即梦|可灵|智谱|零一|月之暗面")
    extra = []
    if _GATE_EXTRA.exists():
        extra = [w.strip() for w in _GATE_EXTRA.read_text(encoding="utf-8").splitlines() if w.strip()]
    if extra:
        base += "|" + "|".join(re.escape(w) for w in extra)
    return re.compile(base, re.I)


def _chat(prompt: str) -> str:
    import time
    import urllib.request
    import urllib.error
    prov = _pick_provider()
    body = {"model": prov["model"], "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2}
    last = None
    for _ in range(3):  # zai瞬时抖动静默吞掉=空早报(12-07 10:07实锤),必须重试
        try:
            req = urllib.request.Request(prov["url"], data=json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {prov['key']}",
                                                  "Content-Type": "application/json"})
            r = json.loads(urllib.request.urlopen(req, timeout=90).read())
            content = r["choices"][0]["message"]["content"]
            if content and content.strip():
                return content
            last = RuntimeError(f"LLM返回空内容: {str(r)[:120]}")
        except urllib.error.HTTPError as e:
            try:
                _b = e.read().decode(errors="replace")[:300]
            except Exception:
                _b = ""
            # 1301内容过滤=确定性拒绝,重试无效(12-09实锤:毒条目连坐全批3次重试全400):
            # 立即抛专用异常,让调用方走分批容毒,不再浪费重试
            if "contentFilter" in _b or '"1301"' in _b:
                raise _ContentFiltered(_b)
            print(f"[llm] HTTP {e.code} body: {_b[:200]}")  # 吞体盲区教训:错误体必须落日志
            last = e
        except Exception as e:
            last = e
        time.sleep(3)
    raise last or RuntimeError("LLM 调用失败(未知)")


class _ContentFiltered(Exception):
    """GLM 1301 内容过滤整批拒绝——需分批隔离毒条目,重试无效"""


def _extract_json(text: str) -> list:
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return []


def _ensure_cols(conn) -> None:
    """schema 演进:老库缺 llm_cat/llm_why 时补列。新装机首跑 SELECT 前必调
    (旧版只在写回路径 ALTER,新库读到写回前就炸——新装机 E2E 实锤的时序 bug)。"""
    for col in ("llm_cat", "llm_why"):
        if col not in [r[1] for r in conn.execute("PRAGMA table_info(intel_items)")]:
            conn.execute(f"ALTER TABLE intel_items ADD COLUMN {col} TEXT")


def filter_today() -> list[dict]:
    conn = sqlite3.connect("leads.sqlite")
    _ensure_cols(conn)
    today = date.today().isoformat()
    # 增量制:只把未判(llm_cat IS NULL)的条目喂给LLM——全天重喂会随条数滚雪球,
    # listing超长后LLM开始吐空(12-07 10:2x两连空实锤);已判条目直接进返回集
    rows = conn.execute(
        "SELECT source, title, meta, url, llm_cat, llm_why FROM intel_items "
        "WHERE first_seen LIKE ? || '%' AND source != 'bilibili' AND source != 'xkol' ORDER BY id",
        (today,)).fetchall()
    if not rows:
        conn.close()
        return []
    done = [{"source": s, "title": t, "url": u, "cat": c, "why": w or ""}
            for s, t, m, u, c, w in rows if c and c != "无关"]  # 无关=LLM看过没选,不进早报(12-08 A方案落地)
    rows = [(s, t, m, u) for s, t, m, u, c, w in rows if not c]
    if not rows:
        return done  # 全部已判,直接返回今日结果
    conn.close()
    # 硬闸:标题必须本身带 AI 词,社会新闻根本不进 LLM(12-06 实测 LLM 挡不住牵强联想)
    # 词表与豁免集已提为模块级(_gate_regex/AI_NATIVE),由 gate_audit() 反馈环动态补充
    import re as _re
    gate = _gate_regex()
    rows = [r for r in rows if r[0] in AI_NATIVE or gate.search(r[1])]
    if not rows:
        return done
    # 政治敏感排除:地缘冲突类对商业情报无价值,且实测会触发内容红线把整批 400(12-06)
    drop = _GATE_DROP
    rows = [r for r in rows if not drop.search(r[1])]
    if not rows:
        return done
    # 抖动兜底:zai 会偶发返回有内容但无JSON的输出(12-08 09:02实锤,全批次静默成空报)。
    # _chat 只重试空内容/异常,这里对"解析后为空但池子有料"再给两轮机会
    def _prompt_for(seg) -> str:
        listing_seg = "\n".join(f"{i+1}. [{s}] {t} ({m})" for i, (s, t, m, _u) in enumerate(seg))
        return f"""以下是从各平台热榜/技术社区抓到的今日条目:
{listing_seg}

你是 AI 商业情报员。筛选标准(严格执行):
- 保留:标题本身就在讲 AI/大模型/AI产品/AI公司/AI政策/机器人/数字人——AI 是主题,不是联想
- 排除:社会新闻、车祸、明星、游戏、体育,以及任何"AI 或许能用上"的牵强联想;区块链、零知识证明、加密货币、Web3、量子计算等非AI技术同样排除(除非条目明确讲AI与它们的结合)
- 排除:教程视频/课程/学习资料等内容发布——它们是供给不是需求,不算商业化信号(12-10 设计决策)
- @开头条目是KOL的一手推文(个人观点/实践分享),不能按新闻标题标准判:讲AI工具用法、模型对比、Agent实践、行业观察、搞钱/商业化实践的都算相关(圈内档起步,猛料升机会);只有纯闲聊、纯转发、生活流水账才判无关(12-10 修:新KOL推文被新闻标准全灭)
- zhihu 只有提问标题答案未知——纯标题源信息量低:最多选 1 条,仅限全网独家猛料,排最后(bilibili 已于 12-10 全链退役,不进筛选)
输出 JSON 数组,每项: {{"title":"原标题","source":"来源","cat":"热点|产品|机会|圈内","why":"一句话,对想做 AI 生意的人意味着什么"}}
- 热点/产品/机会=商业价值档,最多 8 条,按价值排序
- 圈内=趣闻/技术八卦/人物故事,商业价值弱但保持圈内手感,最多 3 条,排最后
宁缺毋滥,没有合格的就输出空数组 []。只输出 JSON。"""

    # 分批容毒(12-09实锤:一条敏感标题触发1301内容过滤,连坐整批3次重试全400→早报断供):
    # 整批被拦就对半分递归,单条被拦=毒条目标'无关'永久出局,不再重喂
    poison: list = []  # (title,) 毒条目标题

    def _try_batch(seg, depth=0):
        if not seg:
            return []
        try:
            out_seg = _extract_json(_chat(_prompt_for(seg)))
            got = [x for x in out_seg if isinstance(x, dict) and x.get("title")]
            if got or depth > 0:
                return got
            # 顶层空结果兜底重试(子批不重试防指数放大)
            import time as _t
            for _ in range(2):
                _t.sleep(3)
                out_seg = _extract_json(_chat(_prompt_for(seg)))
                got = [x for x in out_seg if isinstance(x, dict) and x.get("title")]
                if got:
                    return got
            return got
        except _ContentFiltered:
            if len(seg) == 1:
                poison.append(seg[0][1])
                print(f"[gate] 毒条目(1301内容过滤,标无关出局): {seg[0][1][:60]}")
                return []
            mid = len(seg) // 2
            return _try_batch(seg[:mid], depth + 1) + _try_batch(seg[mid:], depth + 1)

    items = _try_batch(rows)
    # 筛选结果回写库(llm_cat/llm_why),UI 轮询读库不再烧 LLM
    conn = sqlite3.connect("leads.sqlite")
    _ensure_cols(conn)
    # LLM 复述标题会改写:知乎"怎么看"类前缀会被丢弃/空格会被吞——去前缀+去空白+包含式三兜底
    # source 也取库内真值:LLM 回显的来源名大小写/叫法混乱(HF/Medium/推文/B站),降权硬闸会认不出
    import re as _re2
    _PFX = _re2.compile(r"^(怎么看|如何看待|如何评价|为什么|如何|怎么)\s*")
    _WS = _re2.compile(r"\s+")
    rows_norm = [(_WS.sub("", _PFX.sub("", t)), t, u, s) for s, t, m, u in rows]
    by_key = {t[:12]: (t_full, u, s) for t, t_full, u, s in rows_norm}
    hit_titles = set()  # 本轮被LLM选中的真实条目标题(落选标无关用)
    for x in items:
        key = _WS.sub("", _PFX.sub("", x["title"]))[:12]
        hit = by_key.get(key)
        if not hit:  # 包含式兜底(空白已归零)
            frag = _WS.sub("", x["title"])[:18]
            for t, t_full, u, s in rows_norm:
                if frag in t or t[:18] in frag:
                    hit = (t_full, u, s); break
        if hit:
            t_full, u, s = hit
            hit_titles.add(t_full)
            conn.execute("UPDATE intel_items SET llm_cat=?, llm_why=? WHERE title=?",
                         (x.get("cat", "")[:20], x.get("why", "")[:120], t_full))
            x["url"] = u
            x["source"] = s
            x["_real"] = True
        else:
            x.setdefault("url", "")
            x["_real"] = False  # 防幻觉:LLM编造的条目(标题对不上任何真实采集行)不进早报
    items = [x for x in items if x.get("_real")]
    # 落选标'无关'(12-08 A方案落地,晚于计划):本轮喂过但LLM没选的条目落库'无关'——
    # 止住全天重复重喂烧token,统计也不再当"待判";LLM整轮吐空时不标(留给下轮重试)
    if hit_titles:
        for _t, _tf, _u, _s in rows_norm:
            if _tf not in hit_titles:
                conn.execute("UPDATE intel_items SET llm_cat='无关' WHERE title=?", (_tf,))
    # 毒条目落库'无关':1301被拦的敏感条目不标=每天重喂每天炸(12-09)
    for _pt in poison:
        conn.execute("UPDATE intel_items SET llm_cat='无关', llm_why='1301内容过滤拦截' WHERE title=?", (_pt,))
    # 去重:LLM 偶发同一条目输出多遍(12-08实锤bsearch三连),按归一化标题去重
    _seen_t: set = set()
    _dedup = []
    for x in items:
        _k = _WS.sub("", _PFX.sub("", x.get("title", "")))[:18]
        if _k in _seen_t:
            continue
        _seen_t.add(_k)
        _dedup.append(x)
    items = _dedup
    for x in items:
        x.pop("_real", None)
    conn.commit()
    conn.close()
    # 采集层同源同题多行(bing多关键词撞同一新闻,12-08实锤三连):按(源,归一化标题)去重;跨源同题保留=多源佐证
    _final = done + items
    _seen_k: set = set()
    _uniq = []
    for x in _final:
        _k = (x.get("source"), _WS.sub("", _PFX.sub("", x.get("title", "")))[:18])
        if _k in _seen_k:
            continue
        _seen_k.add(_k)
        _uniq.append(x)
    return _cap_title_only(_uniq)


def _cap_title_only(result: list) -> list:
    """纯标题源降权(12-08设计决策):B站=视频标题无正文,知乎=提问标题答案未知,
    凭标题筛选无意义——两者合计最多 1 条出报。硬闸兜底:LLM 漏看提示词也拦得住。
    只影响返回集(早报/UI),库里已判 llm_cat 记录不动。"""
    title_only = ("bilibili", "zhihu")
    if sum(1 for x in result if x.get("source") in title_only) <= 1:
        return result
    seen, capped = 0, []
    for x in result:
        if x.get("source") in title_only:
            if seen >= 1:
                continue
            seen += 1
        capped.append(x)
    return capped


def _kw_ok(kw: str) -> bool:
    """动态词表收词闸(12-08首日实锤污染:Tesla SpaceX/Neural Defor/Zoom video c):
    ①完整词,超长直接弃(不截断——截断出的残词进正则毫无意义) ②含空格的英文多词短语不收
    (真模型名基本是单词或已在主词表的复合词) ③最少2字。宁可少收,误收污染闸。"""
    kw = kw.strip()
    if not 2 <= len(kw) <= 12:
        return False
    if " " in kw and any(c.isascii() and c.isalpha() for c in kw):
        return False
    return True


def gate_audit(n: int = 20) -> str:
    """闸杀抽检反馈环(12-08用户设计):每日从被硬闸杀的条目随机抽 n 条给 LLM 语义复检,
    档位三选一(确定/疑似/无关,12-08设计决策弃0-1自评数字——LLM报数字有过度自信+整数尾巴幻觉,
    打标签一致性更好):**确定**=误杀,提炼**可复用关键词**(如'Qwen',非一次性标题)追加进
    gate_extra_words.txt;**疑似**只计数不补词(等主LLM筛选兜底或下轮抽检);**无关**=正常拦截。
    下一轮 _gate_regex() 现读现合成,同类条目自动放行。防污染三闸:'AI是主题不是联想'硬标准
    +关键词去重+动态词表封顶 _GATE_CAP。成本=每日1次小LLM调用。返回一句话审计结果。"""
    import random
    conn = sqlite3.connect("leads.sqlite")
    _ensure_cols(conn)
    today = date.today().isoformat()
    rows = conn.execute(
        "SELECT source, title FROM intel_items WHERE first_seen LIKE ? AND llm_cat IS NULL "
        "AND source != 'bilibili' ORDER BY id",
        (today + "%",)).fetchall()
    conn.close()
    gate = _gate_regex()
    # 被杀池=今日未判且非豁免源且未命中词表(敏感词条目是有意丢弃,不参与复检)
    killed = [(s, t) for s, t in rows
              if s not in AI_NATIVE and not _GATE_DROP.search(t) and not gate.search(t)]
    if not killed:
        return "闸杀抽检:今日无可复检条目"
    sample = random.sample(killed, min(n, len(killed)))
    listing = "\n".join(f"{i+1}. [{s}] {t}" for i, (s, t) in enumerate(sample))
    prompt = f"""以下条目此前被关键词闸拦下(来自热榜/社区混合源,标题为原始标题):
{listing}

你是 AI 情报质检员,逐条判断:标题本身是否在讲 AI/大模型/AI产品/AI公司/AI政策/机器人/数字人。
标准(严格执行,防牵强联想):AI 必须是主题,不是"或许能用上"的联想;社会新闻/游戏/体育/明星判"无关"。
每条给一个档位(三选一):"确定"(标题铁定在讲AI主题)/"疑似"(像但拿不准)/"无关"(不是AI主题)。
输出 JSON 数组,每项: {{"title":"原标题","label":"确定|疑似|无关","keyword":"仅当label=确定时给一个可复用关键词:必须是模型名/AI公司名/AI技术术语(如Qwen/智谱/具身智能/神经辐射场);公司名只有本身是AI公司才算(OpenAI/Anthropic可以,Tesla/Zoom/SpaceX不算);必须是完整词,≤12字,不许截断;新闻一次性标题不算;其余给空字符串"}}
只输出 JSON。"""
    out = _extract_json(_chat(prompt))
    hits = []
    suspect = 0
    for x in out:
        if not (isinstance(x, dict) and x.get("title")):
            continue
        label = str(x.get("label") or "").strip()
        kw = str(x.get("keyword") or "").strip()
        if label == "确定" and _kw_ok(kw):
            hits.append(kw)
        elif label == "疑似":
            suspect += 1
    if not hits:
        return f"闸杀抽检:复检{len(sample)}条,0误杀" + (f",疑似{suspect}条(不补词)" if suspect else "")
    existing = set()
    if _GATE_EXTRA.exists():
        existing = {w.strip() for w in _GATE_EXTRA.read_text(encoding="utf-8").splitlines() if w.strip()}
    new_words = [w for w in dict.fromkeys(hits) if w not in existing]
    if new_words:
        merged = sorted(existing | set(new_words))[:_GATE_CAP]
        _GATE_EXTRA.write_text("\n".join(merged) + "\n", encoding="utf-8")
    return (f"闸杀抽检:复检{len(sample)}条,误杀{len(hits)}条,"
            f"词表+{len(new_words)}词" + (f"({','.join(new_words)})" if new_words else "(均为已有词)")
            + (f",疑似{suspect}条" if suspect else ""))


if __name__ == "__main__":
    for x in filter_today():
        print(f"[{x.get('cat','?')}] ({x.get('source','?')}) {x.get('title','')[:40]} — {x.get('why','')[:50]}")
