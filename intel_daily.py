import dib_config as _dibcfg  # 公开版配置层:环境变量>.env>默认值
"""intel_daily.py — AI 情报早报(耳 v2 · 每日早 9 点)
流程:四源采集 → LLM 筛 AI 相关 → 雷达战果统计 → LLM 总结 → notify 通道推送
用法: python3 intel_daily.py --send   (默认 dry-run 只打印)
"""
import argparse
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).parent
import l1_intel
import l2_intel
try:
    import notify  # 推送通道适配器(可选:仓库未带时走 stdout,由外部调度器/cron 投递)
except ImportError:
    notify = None

# 来源码→中文名(纯报告层显示,12-10 使用反馈存档区英文码看不懂)
SRC_CN = {"zhihu": "知乎", "github": "GitHub", "hn": "HN", "qbitai": "量子位", "reddit": "Reddit", "youtube": "YouTube",
          "sw": "SimonW", "lw": "LilianW", "hf": "HF论文", "buzzing": "Buzzing",
          "medium": "Medium", "x": "X博主", "verge": "TheVerge", "dm": "DeepMind",
          "openai": "OpenAI", "36kr": "36氪", "bsearch": "Bing搜索", "zsearch": "实时搜索"}
from l2_intel import _chat


def _chat_strong(prompt: str, temperature: float = 0.5) -> str:
    """速览专用强模型通道(12-10:主链glm-4-flash免费但写"需关注/评估潜力"空话不听禁令)。
    分级链:rightcode claude(403已失效,留着以防复活)→glm-5.3(与Hermes主会话共钥,
    白天并发429,清晨cron窗口大概率可用)→glm-4.7(1113余额耗尽,死马当活马医)→
    _chat(flash,保底不断粮)。任何一级失败静默降级。"""
    import os as _os
    import time as _t
    import urllib.request as _ur
    env = {}
    try:
        _envf = _os.environ.get("DIB_ENV_FILE") or str(Path(__file__).parent / ".env")
        for line in (open(_envf, encoding="utf-8") if Path(_envf).exists() else []):
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    except Exception:
        env = {}

    def _try(model: str, key: str, url: str = "https://open.bigmodel.cn/api/paas/v4/chat/completions",
             retries: int = 1) -> str:
        for _ in range(retries + 1):
            try:
                body = {"model": model, "messages": [{"role": "user", "content": prompt}],
                        "temperature": temperature}
                req = _ur.Request(url, data=json.dumps(body).encode(),
                                  headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
                r = json.loads(_ur.urlopen(req, timeout=120).read())
                c = r["choices"][0]["message"]["content"]
                if c and c.strip():
                    return c
            except Exception:
                _t.sleep(3)
        return ""

    try:
        if env.get("RIGHTCODE_API_KEY"):
            c = _try("claude-sonnet-4-6", env["RIGHTCODE_API_KEY"],
                     "https://right.codes/claude/v1/chat/completions")
            if c:
                return c
    except Exception:
        pass
    if env.get("GLM_API_KEY"):
        c = _try("glm-5.3", env["GLM_API_KEY"])
        if c:
            return c
        c = _try("glm-4.7", env["GLM_API_KEY"])
        if c:
            return c
    return _chat(prompt)


def news_digest(sel: list = None) -> str:
    """实时新闻速览 v2(12-10 用户终拍:仿晨报成文体——「一、模型层:小标题」+
    叙述+数字,不要链接不要▸标题堆。原料=现场搜索完整摘要(400字/条,zai_raw)+
    当日新闻源标题;数字只准出自原料,防编造)"""
    import re as _re
    # 原料1:现场实时搜索完整摘要(成文的信息密度靠原料,截断的库存meta撑不起)
    raw = []
    try:
        import l1_intel
        raw = l1_intel.zai_raw() or []
    except Exception:
        raw = []
    # 原料2:当日新闻源标题补充(bsearch/36kr/qbitai,标题自带事实;绕开主筛子
    # "无关"误标——12-10实锤:商业档每轮只取8条,没进前8的当天大新闻被名额挤死)
    conn = sqlite3.connect(ROOT / "leads.sqlite")
    today = date.today()
    cutoff = date.fromordinal(today.toordinal() - 1)  # 12-11新鲜度闸(设计决策A):昨天含,前天起拦
    rows = conn.execute(
        "SELECT title, meta, source, url, first_seen FROM intel_items "
        "WHERE source IN ('zsearch', 'bsearch', '36kr', 'qbitai') "
        "AND first_seen LIKE ? || '%' ORDER BY id",
        (today.isoformat(),)).fetchall()
    conn.close()

    def _pub_date(text: str, url: str):
        """从URL/文本解析发布日期;解析不了返回None(兜底走最早入库日)。
        12-11实锤:bsearch每天重采旧文,first_seen=当天会把上周旧闻混进速览——
        发布日期才是真相,qbitai等URL带/年/月/日/直接解,文本里抓'N月N日/X天前'"""
        m = _re.search(r"/(\d{4})/(\d{1,2})/(\d{1,2})/", url or "")
        if not m:
            m = _re.search(r"(\d{4})[-/.年]\s*(\d{1,2})[-/.月]\s*(\d{1,2})", (text or "")[:120])
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                pass
        m = _re.search(r"(\d{1,2})月(\d{1,2})日", (text or "")[:120])
        if m:
            try:
                return date(today.year, int(m.group(1)), int(m.group(2)))
            except ValueError:
                pass
        m = _re.search(r"(\d+)\s*天前", (text or "")[:60])
        if m:
            return date.fromordinal(today.toordinal() - int(m.group(1)))
        if _re.search(r"(\d+)\s*小时前", (text or "")[:60]):
            return today
        return None

    def _norm(t):
        return _re.sub(r"\s+", "", t or "")[:18]
    # 去重按归一化标题,同题取最早first_seen那行——重采旧文的最早入库在几天前,
    # 发布日解析不出时它就是新鲜度的下界(12-11用户实锤"速览跟昨天一样"的病根)
    _seen, titles = set(), []
    _earliest = {}
    for r in rows:
        k = _norm(r[0])
        fs = (r[4] or "")[:10]
        if k in _earliest and fs >= _earliest[k]:
            continue
        _earliest[k] = fs
    for r in rows:
        k = _norm(r[0])
        if k in _seen:
            continue
        _seen.add(k)
        t, w = r[0], (r[1] or "").replace("搜索·", "")
        pd_ = _pub_date(f"{t} {w[:80]}", r[3] or "")
        gate = pd_ or date.fromisoformat(_earliest[k])
        if gate < cutoff:
            continue  # 发布日或最早入库日早于昨天→旧闻,拦在LLM外
        titles.append((t, w, r[2], pd_ or today))
    for x in (sel or []):
        t = (x.get("title") or "").strip()
        if t and _norm(t) not in _seen:
            _seen.add(_norm(t))
            titles.append((t, x.get("why") or "", x.get("source") or "", today))
    # 12-11:现场搜索的完整摘要也过一遍日期闸(摘要里常有"12月9日"字样,
    # 搜索源oneWeek过滤挡不住同周旧闻;解析不出日期的视为今天)
    raw = [(it, _pub_date(f"{it.get('title', '')} {it.get('content', '')[:120]}", it.get('url', '')) or today)
           for it in raw]
    raw = [(it, pd_) for it, pd_ in raw if pd_ >= cutoff]
    if not raw and not titles:
        return "· 今日48h内新鲜原料不足(搜索+新闻源全被日期闸拦下),速览本轮缺席,条目清单不受影响"
    # 标题按事实密度排序(数字/参数/金额/动作动词——"HappyWan 45秒"必进池)
    _FACT = _re.compile(r"\d|[万亿%$]|参数|发布|融资|估值|开源|免费|上线|评测|榜单|补丁|政策|警告|亿元|美元")
    def _fs(t):
        return len(_FACT.findall(t or ""))
    titles = sorted(titles, key=lambda x: -_fs(x[0]))
    parts = []
    if raw:
        parts.append("【搜索完整摘要】\n" + "\n".join(
            f"◇ {it.get('title', '')[:80]}【{pd_.isoformat()}】\n摘要:{it.get('content', '')[:400]}"
            for it, pd_ in raw[:14]))
    if titles:
        parts.append("【新闻标题】\n" + "\n".join(
            f"- {t[:70]}｜{(w or '')[:60]}｜{s}｜发布{pd_.isoformat()}" for t, w, s, pd_ in titles[:12]))
    listing = "\n\n".join(parts)
    prompt = f"""{listing}

你是AI行业分析师,给做AI生意的人写"今日AI大事简报"(成文体)。铁律:
- 只用上面原料里的事实与数字,原料没写的一个数字都不许编;混入的旧闻/目录页/软文直接跳过
- 原料每行尾的【日期】=发布日:只写日期为今天或昨天的条目,更早的一律跳过;昨天的写明"昨日"
- 结构固定(仿下例体例):
一、模型层:8-14字概括
1-2句导语点最重磅事件(含数字),然后2-4条条目,每条"主体+动作+具体数字+一句为什么重要"
二、产品层:同上
三、行业层:同上
一句话总结:今日主旋律
- 某层当日没硬料就写一行"今日平静。",不硬凑
- 语气=老练分析师:直接说"谁做了什么、数字多少、对做AI生意的人意味着什么"
- 封杀空话:需关注/可关注/值得关注/有重要意义/有潜在影响/潜力/前景/揭示趋势
- 小标题必须有信息量(点名主体/事件/数字),封杀"涌现/加剧/加速/变化/赋能"这类空泛词——要"主体+动作+数字"式命名,不要"新模型涌现,竞争加剧"式空泛
- 每条的关键主体和关键数字用**加粗**,如:**甲模型**(**N万亿参数**MoE、激活N亿)——占位符勿照抄,用原料真主体真数字
- 一句话总结具体点名今日最该记住的主体+事件,禁止把三个小标题复述一遍
- 不写链接,不写来源名,不用编号列表符号以外的markdown
- 总长450-750字
参考体例(只模仿结构与信息密度——内容全部是虚构占位符,严禁把甲乙丙丁/某机构/占位数字抄进正文):
一、模型层:两强对撞,榜单换主
昨日某机构发布评测——甲模型以N分居首,乙模型第二;国产丙模型首次进前十。
- 丙模型(昨日发布):N万亿参数MoE、激活N亿、上下文N token,推理已与榜首同档
- 丁模型(昨日):N总参/N激活,主打编程场景
二、产品层:Agent进军某场景
- 某公司昨日推出某Agent:一句功能差异点+管理员可做什么
三、行业层:钱和格局
- 调用量:某周调用量N万亿token,某地区连续N周领先
- 某公司昨日组织调整:一句人事变化+一句含义
一句话总结:点名最该记住的主体+事件。
输出前自查:任何句含封杀词,重写后再输出;任何句子抄了占位符,重写后再输出。"""
    try:
        txt = _chat_strong(prompt)
    except Exception:
        return ""
    out = (txt or "").strip()
    # 12-11数字防编闸(用户实锤):输出里带单位或≥2位的数字串,原料listing找不到的
    # =模型编的(抄prompt示例或参数化脑补,当天"2.74万亿MoE"实锤)——整句砍,宁缺毋假
    _nums = set(_re.findall(r"\d+(?:\.\d+)?(?:万亿|亿|万)?", listing))
    _guarded = []
    for ln in out.splitlines():
        bad = [n for n in _re.findall(r"\d+(?:\.\d+)?(?:万亿|亿|万)?", ln)
               if (len(n) >= 2 or "亿" in n or "万" in n) and n not in _nums]
        _guarded.append("" if bad else ln)
    out = "\n".join(_guarded)
    # 机械后处理(12-10:flash兜底不听禁令——空话从句直接砍;**加粗砍,微信纯文本不吃markdown)
    _BAN_CLAUSE = _re.compile(r"[,。;——][^。\n]{0,60}?(需关注|需评估|可关注|值得关注|应用潜力|应用前景|有重要意义|有潜在影响)[^。\n]{0,20}[。;\n]?")
    out = "\n".join(_BAN_CLAUSE.sub("。", ln) for ln in out.splitlines())
    # **加粗保留(HTML渲染成<b>,文字版渲染时剥掉);flash常写单星*词*,归一成**;残星清掉
    out = _re.sub(r"(?<!\*)\*([^*\n]{2,40})\*(?!\*)", r"**\1**", out)
    out = _re.sub(r"(?<!\*)\*(?!\*)", "", out)
    out = _re.sub(r"\n{3,}", "\n\n", out).strip()
    # 抖动兜底:空输出不给空盒子,直接省略板块
    return out if len(out) > 80 else ""


def radar_stats() -> str:
    """双线战果(12-09设计决策A+B):获客爬虫线(LEAD)+情报漏斗线,新LEAD带卡摘要。
    爬虫线数字来自每日08:00爬虫cron(job见scripts/leadgen-crawl-daily.sh);爬虫停跑时如实报0不装死。
    12-26 设计决策:C线zsearch死源后此板块长期空内容,整板块停用(返回空串,各渲染处自动跳过)。"""
    return ""
    today = date.today().isoformat()
    n_posts, n_judged = conn.execute(
        "SELECT COUNT(*), (SELECT COUNT(*) FROM llm_judgements j JOIN raw_posts r ON r.id=j.post_id WHERE r.first_seen LIKE ? || '%') FROM raw_posts WHERE first_seen LIKE ? || '%'",
        (today, today)).fetchone()
    leads = conn.execute(
        """SELECT COUNT(*) FROM llm_judgements j JOIN raw_posts r ON r.id=j.post_id
           LEFT JOIN lead_hidden hx ON hx.judgement_id = j.id
           WHERE j.verdict='LEAD' AND hx.judgement_id IS NULL
             AND r.first_seen LIKE ? || '%' AND r.platform != 'bilibili'""", (today,)).fetchone()[0]
    # B线:情报漏斗实数(intel_items)——早报自己的产出,天天有数不再显示0
    n_raw, n_keep = conn.execute(
        "SELECT COUNT(*), SUM(llm_cat IS NOT NULL AND llm_cat != '无关') FROM intel_items WHERE first_seen LIKE ? || '%'",
        (today,)).fetchone()
    # C线(12-10设计决策:实时新闻并进雷达战果段):zsearch当日实数+入池标题,战果段一名"雷达战果/实时新闻"
    n_zraw, n_zkeep = conn.execute(
        "SELECT COUNT(*), SUM(llm_cat IS NOT NULL AND llm_cat != '无关') FROM intel_items WHERE source='zsearch' AND first_seen LIKE ? || '%'",
        (today,)).fetchone()
    z_titles = [t[0][:42] for t in conn.execute(
        "SELECT title FROM intel_items WHERE source='zsearch' AND llm_cat IS NOT NULL AND llm_cat != '无关' AND first_seen LIKE ? || '%' ORDER BY id LIMIT 4",
        (today,)).fetchall()]
    # 今日LEAD卡摘要(联动分析的原料)
    cards = conn.execute(
        """SELECT r.source_kw, j.lead_card FROM llm_judgements j JOIN raw_posts r ON r.id=j.post_id
           LEFT JOIN lead_hidden hx ON hx.judgement_id = j.id
           WHERE j.verdict='LEAD' AND hx.judgement_id IS NULL
             AND r.platform != 'bilibili' AND r.first_seen LIKE ? || '%'
           ORDER BY j.id DESC LIMIT 3""",
        (today,)).fetchall()
    conn.close()
    lines = [f"雷达战果/实时新闻:爬取{n_posts}帖/判定{n_judged}/新增LEAD {leads}条·情报采集{n_raw or 0}条/留用{n_keep or 0}条",
             f"实时新闻:搜索采集{n_zraw or 0}条/入池{n_zkeep or 0}条"]
    for kw, card in cards:
        try:
            need = (json.loads(card or "{}").get("need_summary") or "")[:40]
        except Exception:
            need = ""
        if need:
            lines.append(f"· 新LEAD[{kw}] {need}")
    return "\n".join(lines)


def _attach_refs(text: str, ref_items: list) -> str:
    """把 [编号] 引用标记换成原文链接行(12-08使用要求:建议/总结必须可溯源)。
    链接一律从真实采集条目回填,LLM 只标编号不碰 URL——杜绝编造链接。
    12-08二修:①链接带短标签(条目标题智能截断)一一对应 ②同一链接全文只挂一次(挂首次引用处,
    防LLM多个要点重复引用同一批条目时链接刷屏) ③清掉LLM写歪的非数字括号残壳(如[magnitude])。"""
    import re as _re
    from l1_intel import _clean_url
    urls = {}
    for i, x in enumerate(ref_items, 1):
        u = _clean_url(x.get("url", "")) if x.get("url") else ""
        if u:
            urls[i] = u
    out = []
    seen_urls = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        ids = []
        for m in _re.finditer(r"\[([^\[\]]{1,40})\]", line):
            inner = m.group(1)
            if _re.fullmatch(r"[\s\d,nN、]+", inner):  # 单编号[3]或编号列表[1, 5, 6]都算引用
                for d in _re.findall(r"\d{1,2}", inner):
                    n = int(d)
                    if n in urls and n not in ids:
                        ids.append(n)
        line = _re.sub(r"\s*\[n?\d{1,2}\]", "", line)  # 单编号标记转纯行文
        line = _re.sub(r"\s*\[[\s\d,nN、]+\]", "", line)  # 编号列表壳(如[1, 5, 6])
        line = _re.sub(r"\s*\[[^\[\]\d]{1,24}\]", "", line).strip()  # LLM写歪的词括号残壳(如[magnitude])
        out.append(line)
        for n in ids:
            if urls[n] in seen_urls:
                continue  # 已挂过的链接不再重复刷屏
            seen_urls.add(urls[n])
            out.append(f"↗ {_ref_label(ref_items[n - 1])}: {urls[n]}")  # 带标签:一眼认出链接对应谁
    return "\n".join(out)


def _ref_label(x) -> str:
    """引用链接的短标签(条目标题智能截断):24字上限,英文按词边界收口,不出残词"""
    t = (x.get("title", "") or "").strip()
    if len(t) <= 24:
        return t
    t = t[:24]
    if any(c.isascii() and c.isalpha() for c in t[-3:]):  # 尾部是英文=可能切在词中间
        sp = t.rfind(" ")
        if sp >= 8:
            t = t[:sp]
    return t.strip().rstrip(",，、;；:：.。-—·").strip() or "原文"


def _numbered_facts(items: list, cap: int = 15) -> str:
    # 带why喂给LLM:只给标题时总结会写成无信息量的名词堆(12-08用户实锤)
    return "\n".join(
        f"{i}. [{x.get('cat', '')}] {x.get('title', '')[:46]} · {x.get('why', '')[:50]}"
        for i, x in enumerate(items[:cap], 1))


def summary(items: list, radar: str) -> str:
    """AI 总结(12-08拍板:150字左右+带[n]引用,链接由 _attach_refs 回填,不淹在条目堆里)"""
    ref = items[:13]
    prompt = f"""以下是今日 AI 情报简报的事实数据(编号用于引用,不许改数字):
{_numbered_facts(ref)}
雷达战果:{radar}

**双线联动(12-09设计决策)**:雷达战果里若列出今日LEAD线索,你的总结必须做联动判断——今日情报趋势与哪条LEAD需求相呼应(如情报说数字人应用爆发+LEAD在找数字人定制=优先跟进),点明关联并给出跟进优先级;情报与LEAD对不上时也明说"今日无联动点"。输出必须4行,每行一个要点,**每行都必须带信息量——说清楚发生了什么事、主体是谁、对做AI生意的人意味着什么,让读者不看链接也能判断要不要点进去**;禁止名词堆(如"关注AI技术发展"这种零信息行):
1.最值得关注:这条是什么事+关键细节+为什么值得你关注(40~80字),末尾标编号[3]
2.热点串讲:把热点条目串成趋势叙述——这几天AI圈在闹什么,每条点出实质(60~100字),标1-3个编号
3.方向信号:一句话点出多条情报的共性方向及其含义,标1个编号
4.今日建议:具体动作(关注什么、找谁、怎么验证),不许空话
好总结的样子(仅示范格式与信息密度,内容禁止照抄):
1.最值得关注:OpenAI发布o5,推理成本降40%,做API产品报价空间打开 [3]
2.热点串讲:这波AI圈在闹三件事——VC循环融资被扒、亚马逊内部写作文化被AI冲垮、纽约学校直接关掉谷歌AI功能,信号是AI应用进入"信任审计期" [1][5][6]
引用格式[数字]纯数字方括号(不要写n,不要逗号列表)。只输出这4行。"""
    return _attach_refs(_chat(prompt), ref)


def biz_advice(items: list[dict], radar: str = "", kols: list | None = None) -> str:
    """商业化建议:基于今日真实情报条目+书签新增,给可执行变现动作(绝不编列表外的事)。
    12-08设计决策:每条必须带[编号]引用,_attach_refs 回填原文链接,可溯源。
    12-26设计决策:书签条目(亲手收藏的实操文章)并入输入编号(接在情报条目后),
    建议优先结合书签实操内容——把文章里的方法/SOP变成可落地动作。"""
    kol_items = []
    for g in (kols or []):
        for t in g["tweets"]:
            kol_items.append({"title": t["title"], "url": t["url"],
                              "cat": (t.get("meta") or "")[:20], "why": "用户书签收藏的实操文章"})
    core = items[:12]
    kols_sel = kol_items[:8]
    ref = core + kols_sel
    if not ref:
        return ""
    kol_blk = "\n".join(
        f"{i}. [{x.get('cat','')}] {x.get('title','')[:46]} · 用户亲手收藏的实操性文章"
        for i, x in enumerate(kols_sel, len(core) + 1)) or "(今日无书签新增)"
    prompt = f"""今日情报条目(真实采集,编号用于引用):
{_numbered_facts(core, cap=12)}
用户书签新增(编号接着上面,建议优先从这里出):
{kol_blk}

你是 AI 生意参谋,服务对象:做获客/AI解决方案的创业者。从上面条目里挑真机会,给 3 条可执行的商业建议。
**重点(12-26设计决策)**:书签条目是用户亲手收藏的实操性干货文章(含完整方法论/工具链/变现SOP),建议优先结合书签内容展开——把文章里的方法直接变成可落地的动作;书签与情报条目相互印证时点明联动。
格式(12-10设计决策:写人话,每条一行,一句完整通顺的中文,主谓宾齐全,禁止黑话开头):
"聚焦<机会方向>，寻找<目标客户群>，<变现动作>，<给客户创造的价值>。"
范例(照这个语感和结构写):聚焦AI模型成本优化，寻找合适的AI解决方案提供商，并明确收费方式，通过提供模型成本优化方案，帮助客户降低开发成本、提升效率。
**每条建议末尾必须标注依据条目编号,格式[编号],一条可引多个如[2][5];写不出编号的机会不许写**
要求:每条≤75字,只依据列表里真实存在的条目,不许编造列表外的新闻或数字。禁止尖括号/省略号/书名号/"盯"字开头。
**输出格式铁律:3 条建议必须是 3 个独立行,每行以数字编号"1."、"2."、"3."开头;绝不许把多条挤进同一行**。"""
    import re as _re
    raw = _re.sub(r"[<>《》]", "", _chat(prompt))
    # 12-26 兜底:flash 偶把 3 条挤一行(第2/3条以动词开头无编号)。长行按动词词首强切。
    if "\n" not in raw.strip() and len(raw) > 110:
        raw = _re.sub(r"(?<=[。！？])\s*(?=(?:聚焦|寻找|开发|提供|打造|结合|优先|建议|关注|把|做|切入|围绕)[\u4e00-\u9fff])", "\n", raw)
    return _attach_refs(raw, ref)


def _linkify(text: str) -> str:
    """↗ 标签: url 行转成「标签 ↗」可点锚点(其余行照常转义)——裸长URL没人知道谁是谁(12-08用户实锤)"""
    import html as _h
    import re as _re
    parts = []
    for line in text.splitlines():
        s = line.strip()
        m = _re.match(r"^↗\s*(.*?)\s*[:：]?\s*(https?://\S+)$", s)
        if m:
            label, u = m.group(1).rstrip(":：").strip(), m.group(2)
            if label and not label.startswith("http"):
                parts.append(f'<a class="lnk" href="{_h.escape(u, quote=True)}" target="_blank">{_h.escape(label)} ↗</a>')
            else:
                parts.append(f'<a class="lnk" href="{_h.escape(u, quote=True)}" target="_blank">{_h.escape(u)}</a>')
        else:
            parts.append(_h.escape(line))
    return "<br>".join(parts)


def _lead_entries(cap: int = 5) -> list:
    """今日新LEAD(含原帖获客链接)——早报独立板块原料(12-09设计决策:LEAD带链接成板块,全部弄到一份里)。
    LEAD漏斗=可选能力:未跑获客管线(无 llm_judgements 表)时板块自动隐藏,不炸早报。"""
    conn = sqlite3.connect("leads.sqlite")
    _tbl = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='llm_judgements'"
    ).fetchone()[0]
    if not _tbl:
        return []
    today = date.today().isoformat()
    rows = conn.execute(
        """SELECT r.source_kw, j.lead_card, r.text, r.url FROM llm_judgements j
           JOIN raw_posts r ON r.id=j.post_id
           LEFT JOIN lead_hidden hx ON hx.judgement_id = j.id
           WHERE j.verdict='LEAD' AND hx.judgement_id IS NULL
             AND r.first_seen LIKE ? || '%' AND r.platform != 'bilibili'
           ORDER BY j.id DESC LIMIT ?""",
        (today, cap)).fetchall()
    conn.close()
    out = []
    for kw, card, text, url in rows:
        try:
            d = json.loads(card or "{}")
            need = (d.get("need_summary") or d.get("suggested_pitch") or "")[:60]
        except Exception:
            need = (text or "")[:60]
        out.append({"kw": (kw or "").strip(), "need": need, "url": url or ""})
    return out


def _bookmark_full(url: str) -> str:
    """从 vault x-bookmarks/items/ 找 url 对应的全文档案,返回「## 原帖全文」起的
    完整内容(含转发评论①/②、长文分块)。找不到返回空串。"""
    import pathlib
    vdir = pathlib.Path(_dibcfg.cfg("VAULT_BOOKMARKS", ""))  # 书签专栏=可选插件
    if not vdir.exists() or not url:
        return ""
    for p in vdir.glob("*.md"):
        try:
            head = p.read_text(errors="replace")[:800]
            if url in head:
                txt = p.read_text(errors="replace")
                i = txt.find("## 原帖全文")
                return txt[i:].strip() if i >= 0 else ""
        except Exception:
            continue
    return ""


_PACK_BASE = _dibcfg.cfg("VAULT_BOOKMARKS", "")  # 研究包(可选)

# 研究包正文样式 scoped 移植(类名换 bks/bkf 防与早报 .sec/.full 冲突;全部收在 .bkx 下)
_PACK_CSS = """
.bkx{margin-top:6px}
.bkx .inner{padding:2px 6px 14px;border-top:1px solid var(--line)}
.bkx .sub{font-size:12.5px;color:var(--muted);margin:8px 0 4px}
.bkx .sub a{color:#3355aa;text-decoration:none}
.bkx .an{font-size:13.5px;padding:6px 0 10px;color:#333}
.bkx .an b{color:var(--text)}
.bkx .art{margin-top:4px}
.bkx h3.hd{font-size:15.5px;font-weight:700;margin:18px 0 8px;padding:5px 9px;background:var(--head,var(--panel));border-left:4px solid var(--text)}
.bkx h4.hd2{font-size:14px;font-weight:700;margin:14px 0 6px}
.bkx p.pt{text-indent:2em;margin:0 0 10px;white-space:pre-wrap;word-break:break-word;color:#222;font-size:14px;line-height:1.95}
.bkx p.pt b{color:#000;background:#f5efdc;padding:0 2px;border-radius:2px}
.bkx p.pt a{color:#3355aa;text-decoration:none;word-break:break-all}
.bkx p.cmt{background:var(--quote,#f4f2ec);border-left:3px solid #b0a070;margin:0 0 10px;padding:8px 12px;font-size:13px;white-space:pre-wrap;word-break:break-word;color:#3a3a34}
.bkx h4.lblq{color:#6a5a2a;font-size:12.5px;margin:12px 0 4px}
.bkx figure.infig{margin:6px 0 14px}
.bkx figure.infig img{width:100%;height:auto;border:1px solid var(--line);border-radius:3px;display:block;cursor:zoom-in}
.bkx figure.infig figcaption{font-size:11px;color:var(--muted);margin-top:3px;text-align:center}
.bkx .imgs{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin-top:10px}
.bkx .imgs img{width:100%;height:auto;border:1px solid var(--line);border-radius:3px;display:block;cursor:zoom-in}
.bkx details.bks{background:var(--card);border:1px solid var(--line);margin-top:8px;border-radius:4px}
.bkx details.bks>summary{cursor:pointer;padding:10px 12px;font-weight:700;font-size:14px;list-style:none;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.bkx details.bks>summary::-webkit-details-marker{display:none}
.bkx details.bks>summary::before{content:"▸";color:var(--muted);font-size:12px}
.bkx details.bks[open]>summary::before{content:"▾"}
.bkx .tag{flex:none;font-size:10.5px;font-weight:600;border:1px solid;border-radius:2px;padding:1px 6px}
.bkx .t-c{color:#7a5b17;border-color:#c9a84c;background:#faf6e8}
.bkx .t-t{color:#2e5e8a;border-color:#8ab0c9;background:#eef5fa}
.bkx .t-o{color:#5b6b5b;border-color:#a8b8a8;background:#f0f4ef}
.bkx details.bkf{margin:4px 0 10px}
.bkx details.bkf>summary{cursor:pointer;font-size:12.5px;color:var(--muted);list-style:none;padding:4px 0}
.bkx details.bkf>summary::-webkit-details-marker{display:none}
#lightbox{display:none;position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:9;align-items:center;justify-content:center;cursor:zoom-out}
#lightbox img{max-width:96vw;max-height:96vh}
"""

_LIGHTBOX_JS = """<div id="lightbox" onclick="this.style.display='none'"><img id="lbimg"></div>
<script>function lb(el){document.getElementById('lbimg').src=el.src;document.getElementById('lightbox').style.display='flex';}
function _op(){var t=document.querySelector(location.hash||' ');if(t&&t.tagName==='DETAILS')t.open=true;}
window.addEventListener('hashchange',_op);window.addEventListener('load',_op);</script>"""


def _bookmark_rich(url: str) -> str:
    """从当日/昨日「商业机会研究包」HTML 抠该条目的完整图文区块(论文排版正文+
    逐段锚定图+画廊,书签巡检 cron 的成品,零重复渲染)。按 status id 定位
    (档案 url 可能带脏尾巴),details 嵌套平衡抠取,类名换 bks/bkf 防冲突。
    找不到返回空串(渲染层回落纯文本全文)。"""
    import re as _rr, pathlib
    from datetime import date as _date, timedelta as _td
    m = _rr.search(r"status/(\d+)", url or "")
    if not m:
        return ""
    sid = m.group(1)
    base = pathlib.Path(_PACK_BASE)
    _dt = _rr.compile(r"<details[^>]*>|</details>")
    for back in (0, 1):
        p = base / f"商业机会研究包_{(_date.today() - _td(days=back)).isoformat()}.html"
        if not p.exists():
            continue
        h = p.read_text(errors="replace")
        i = h.find(f"status/{sid}")
        if i < 0:
            continue
        st = h.rfind("<details class=sec", 0, i)
        if st < 0:
            continue
        depth, j = 0, st
        while j < len(h):
            mo = _dt.search(h, j)
            if not mo:
                return ""
            depth += 1 if mo.group(0).startswith("<details") else -1
            if depth == 0:
                block = h[st:mo.end()]
                block = block.replace("class=sec", "class=bks").replace("class=full", "class=bkf")
                return block
            j = mo.end()
    return ""


def _kol_entries() -> list:
    """书签专栏(12-26 拍板:KOL专栏改「我的X书签新增」):全量不筛选,
    按收藏作者动态分组(书签作者任意,不再用固定名单);
    每条带全文(full 字段,读 vault 书签档案,HTML 侧可展开直读)。"""
    conn = sqlite3.connect("leads.sqlite")
    today = date.today().isoformat()
    rows = conn.execute(
        "SELECT title, url, meta FROM intel_items "
        "WHERE source='xkol' AND first_seen LIKE ? || '%' ORDER BY id",
        (today + "%",)).fetchall()
    conn.close()
    import re as _rr
    grouped, order = {}, []
    for t, u, m in rows:
        mm = _rr.match(r"@(\w+):\s*(.+)", t or "")
        if not mm:
            continue
        handle = mm.group(1)
        if handle not in grouped:
            author = handle
            if "收藏·" in (m or ""):
                author = m.split("收藏·")[0].strip() or handle
            grouped[handle] = {"sn": author, "tweets": []}
            order.append(handle)
        grouped[handle]["tweets"].append(
            {"sn": grouped[handle]["sn"], "title": mm.group(2), "url": u,
             "meta": m or "", "full": _bookmark_full(u), "rich": _bookmark_rich(u)})
    return [grouped[h] for h in order]


def _select(items: list) -> tuple:
    """精选集(文字版/HTML共用同一口径):商业档≤10+圈内≤3"""
    core = [x for x in items if (x.get("cat") or "热点") != "圈内"][:10]
    insider = [x for x in items if x.get("cat") == "圈内"][:3]
    return core, insider


def _norm_cat(x) -> str:
    c = (x.get("cat") or "热点").strip()
    return c if c in ("机会", "产品", "热点", "圈内") else "热点"


def _advice_html(advice: str, ref: list) -> str:
    """商业化建议一对一卡片(12-10 设计决策:不揉成一坨,每条建议独立成卡,配对列出依据原文链接)。
    ref=编号对应的精选条目(与 biz_advice 的 _numbered_facts 同序)。"""
    import re as _re
    import html as _h
    from l1_intel import _clean_url
    if not (advice or "").strip() or not ref:
        return ""
    # 12-10晚:flash偶把多条编号建议挤成一行("…时间。2. 聚焦…。3. 聚焦…"),
    # 一行=一卡=糊成一坨——先按句内编号边界切行再进卡循环
    advice = _re.sub(r"(?<=[。;；!?！？])\s*(?=\d+[\.、]\s*[\u4e00-\u9fff])", "\n", advice)
    cards = []
    cur = None  # (text, links) —— 当前建议卡;后面紧跟的↗行归它
    for line in advice.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("↗"):
            # ↗ label: url —— _attach_refs 的回填链接,归当前建议卡(12-10:LLM偶丢编号,按紧跟关系配对最稳)
            m = _re.match(r"^↗\s*(.*?)\s*[:：]?\s*(https?://\S+)$", s)
            if m and cur:
                label, u = m.group(1).rstrip(":：").strip(), m.group(2)
                cur[1].append(f'<a href="{_h.escape(u, quote=True)}" target="_blank">{_h.escape(label[:38])} ↗</a>')
            continue
        if cur:
            cards.append(cur)
        txt = _re.sub(r"^\s*\d+[\.、]\s*", "", _re.sub(r"\s*(\[\d+\])+\s*", " ", s)).strip()
        cur = [txt, []]
        # 编号兜底:有[n]但没跟↗行时,按索引补链接
        for n in _re.findall(r"\[(\d+)\]", s):
            try:
                it = ref[int(n) - 1]
                u = _clean_url(it.get("url", ""))
                if u:
                    cur[1].append(f'<a href="{_h.escape(u, quote=True)}" target="_blank">{_h.escape((it.get("title") or "")[:38])} ↗</a>')
            except Exception:
                pass
    if cur:
        cards.append(cur)
    out = []
    for i, (txt, links) in enumerate(cards, 1):
        src = f'<p class="advc-src">{" ".join(links)}</p>' if links else ""
        out.append(f'<div class="advc"><p class="advc-t">{i}. {_h.escape(txt)}</p>{src}</div>')
    if not out:
        return ""
    # 12-26 拍板:删「一对一(建议↔依据)」文案;结构对齐 A' 模板(.blk/.bd)
    return (f'<details class="blk" id="s2" open><summary><i class="dot" style="background:#6b5310"></i>商业化建议'
            f'<span class="cnt">{len(out)} 条</span></summary>'
            f'<div class="bd">{"".join(out)}</div></details>')


def daily_summary(recap: str, advice: str, items: list, kols: list) -> str:
    """AI 总结(12-26 拍板):总结今天**整份日报**——情报主线+书签实操文章与情报的呼应+今日最值得跟进的一件事。
    (旧 summary 改名「AI新闻速递」只做大事速览,不承担总结职责。)"""
    facts = "；".join(x.get("title", "")[:40] for x in (items or [])[:12])
    kol_titles = "；".join(t.get("title", "")[:40] for g in (kols or []) for t in g.get("tweets", [])[:8])
    if not (facts or kol_titles):
        return ""
    prompt = f"""今日AI新闻速递(已生成,供参考):
{(recap or "")[:600]}

今日情报条目标题: {facts[:900]}
今日书签新增(用户亲手收藏的实操性文章): {kol_titles[:600]}
今日商业化建议: {(advice or "")[:400]}

你是早报主编。用 3-4 行总结今天**整份日报**:①今日情报主线是什么(一句话说清发生了什么)②书签实操文章与情报趋势的呼应点(哪条书签最值得深读、为什么)③今日最值得跟进的一件事+理由。写人话,每行有信息量让读者不看链接也能判断,禁止名词堆。每行≤60字。只输出这几行。"""
    try:
        return _chat(prompt)
    except Exception:
        return ""


def report_html(items: list[dict], radar: str, total_raw: int, summary_text: str, advice: str = "", topic_analysis: str = "",
                archive: list = None, leads: list = None, topics: list = None, topic_failed: list = None,
                kols: list = None, digest: str = "", daily_sum: str = "") -> str:
    """早报电子报 A' 版(12-26 拍板):A案 Arc 浅 token+**目录左置**(PC粘性左栏,手机转顶部横滑chips);
    「AI新闻速递」(旧summary,只做大事速览)+尾部「AI总结」(总结整份日报);书签专栏rich图文+灯箱;
    全折叠纪律保留(速递/建议默认开,其余收起)。"""
    import html as _h
    from l1_intel import _clean_url
    CATC = {"热点": "#8c3417", "产品": "#1f4b3f", "机会": "#6b5310", "圈内": "#525f6b"}
    GL = (("机会", "机会"), ("产品", "产品"), ("热点", "热点"), ("圈内", "圈内趣闻"))
    now = datetime.now().strftime("%m-%d %H:%M")

    def _row(x, cat=None):
        cat = cat or _norm_cat(x)
        t, why, u, s = x.get("title", ""), x.get("why", ""), _clean_url(x.get("url", "")), x.get("source", "")
        c = CATC.get(cat, "#444")
        s = SRC_CN.get(s, s)
        link = f'<a class="src" href="{_h.escape(u, quote=True)}" target="_blank">原文 ↗</a>' if u else ""
        return (f'<div class="row"><span class="tag" style="color:{c};border-color:{c}">{_h.escape(cat)}</span>'
                f'<div class="rb"><a class="t" href="{_h.escape(u or "#", quote=True)}" target="_blank">{_h.escape(t)}</a>'
                f'<p class="w">{_h.escape(why)}</p>'
                f'<div class="m"><span>{_h.escape(s)}</span>{link}</div></div></div>')

    body, toc = [], []
    for i, (cat, gl) in enumerate(GL):
        grp = [x for x in items if _norm_cat(x) == cat]
        if not grp:
            continue
        aid = f"g{i}"
        rows = "".join(_row(x, cat) for x in grp)
        body.append(f'<details class="blk" id="{aid}"><summary><i class="dot" style="background:{CATC[cat]}"></i>{gl}<span class="cnt">{len(grp)}</span></summary><div class="bd">{rows}</div></details>')
        toc.append((gl, len(grp), aid))

    # GitHub 热点趋势(12-29 新增需求):全量Top直出,不走LLM筛(位置=四类情报后、书签专栏前)
    gh = _github_entries()
    if gh:
        gh_rows = []
        for x in gh:
            u = _clean_url(x.get("url", ""))
            t0 = x.get("title", "").replace("GitHub: ", "", 1)
            star = ""
            if " (今日+" in t0:
                t0, _b = t0.split(" (今日+", 1)
                star = _b.rstrip(")")
            repo = t0.split(" — ", 1)[0]
            cn = x.get("cn")
            tt = _h.escape(f"{repo} — {cn}" if cn else repo)
            mtxt = f"今日+{_h.escape(star)} · trending" if star else "trending · daily"
            gh_rows.append(f'<div class="row"><span class="tag" style="color:#24292f;border-color:#24292f">GH</span>'
                           f'<div class="rb"><a class="t" href="{_h.escape(u or "#", quote=True)}" target="_blank">{tt}</a>'
                           f'<div class="m"><span>{mtxt}</span><a class="src" href="{_h.escape(u, quote=True)}" target="_blank">仓库 ↗</a></div></div></div>')
        body.append(f'<details class="blk" id="sg"><summary><i class="dot" style="background:#24292f"></i>GitHub 热点趋势<span class="cnt">{len(gh)}</span></summary><div class="bd">{"".join(gh_rows)}</div></details>')
        toc.append(("GitHub 热点", len(gh), "sg"))

    # 书签专栏(12-26:我的X书签新增,rich图文优先,回落纯文本)
    if kols is None:
        kols = _kol_entries()
    kol_total = sum(len(g["tweets"]) for g in kols) if kols else 0
    if kols:
        kol_rows = []
        for g in kols:
            n = len(g["tweets"])
            tw = ""
            import re as _rr
            for t in g["tweets"]:
                if t.get("rich"):
                    inner_part = f'<div class="rich">{t["rich"]}</div>'
                else:
                    fh = _rr.sub(r"^## (.+)$", r"**\1**", t.get("full") or "", flags=_rr.M)
                    inner_part = f'<div class="bfull">{_md_inline(fh)}</div>' if fh else ""
                tw += (f'<details class="kcard"><summary>'
                       f'<span class="kt">{_h.escape(t["title"])}</span>'
                       f'<a class="src" href="{_h.escape(t["url"], quote=True)}" target="_blank">原文 ↗</a></summary>'
                       f'<div class="km"><span>{_h.escape(t["meta"])}</span></div>'
                       f'{inner_part}</details>')
            kol_rows.append(f'<details class="blk kgrp"><summary><i class="dot" style="background:#8a3b2e"></i>{_h.escape(g["sn"])}<span class="cnt">{n}</span></summary><div class="bd bd2">{tw}</details>')
        body.append(f'<details class="blk" id="sk"><summary><i class="dot" style="background:#8a3b2e"></i>推特专栏<span class="cnt">{kol_total}</span></summary><div class="bd bd2">{"".join(kol_rows)}</details>')
        toc.append(("推特专栏", kol_total, "sk"))

    # 自媒体推荐选题(12-29 用户终拍板:并回早报单开一栏):结论+3推荐+盘面,分析文本直出
    if topic_analysis:
        body.append(f'<details class="blk" id="sr" open><summary><i class="dot" style="background:#0e7490"></i>自媒体推荐选题<span class="cnt">今日</span></summary>'
                    f'<div class="bd adv">{_md_inline(topic_analysis)}'
                    f'<div class="m"><span>声浪四象限与全套开头</span><a class="src" href="#sr">本页选题栏 ↗</a></div></div></details>')
        toc.append(("自媒体选题", 0, "sr"))

    # 新LEAD板块(12-09拍板,折叠)
    if leads is None:
        leads = _lead_entries()
    if leads:
        lead_rows = []
        for x in leads:
            u = _clean_url(x.get("url", ""))
            kw, need = _h.escape(x.get("kw", "")), _h.escape(x.get("need", ""))
            link = f'<a class="src" href="{_h.escape(u, quote=True)}" target="_blank">原帖 ↗</a>' if u else ""
            lead_rows.append(f'<div class="row"><span class="tag" style="color:#3a2a63;border-color:#3a2a63">LEAD</span>'
                             f'<div class="rb"><a class="t" href="{_h.escape(u or "#", quote=True)}" target="_blank">{need}</a>'
                             f'<div class="m"><span>{kw}</span>{link}</div></div></div>')
        body.append(f'<details class="blk" id="sl"><summary><i class="dot" style="background:#3a2a63"></i>新 LEAD · 可直接跟进<span class="cnt">{len(leads)}</span></summary><div class="bd">{"".join(lead_rows)}</details>')
        toc.append(("新 LEAD", len(leads), "sl"))

    arch_html = ""
    if archive:
        a = "".join(
            f'<div class="row"><span class="tag" style="color:#8a929b;border-color:#8a929b">存档</span>'
            f'<div class="rb"><a class="t" href="{_h.escape(_clean_url(x.get("url", "")) or "#", quote=True)}" target="_blank">{_h.escape(x.get("title", ""))}</a>'
            f'<div class="m"><span>{_h.escape(SRC_CN.get(x.get("source") or "", x.get("source") or ""))}</span></div></div></div>'
            for x in archive)
        arch_html = f'<details class="blk" id="sa"><summary>其余 {len(archive)} 条 · 全量存档<span class="cnt">{len(archive)}</span></summary><div class="bd">{a}</details>'
        toc.append(("全量存档", len(archive), "sa"))

    advice_html = _advice_html(advice, items[:15])
    # 选题雷达板块已下线(12-29 设计决策"没有存在必要"):文字/HTML两版不再渲染,自动管线停跑;topic_radar模块+/topics手动驾驶舱留码未动

    # 速递块(12-26 拍板二:只放 digest 分形态速览;旧 summary 四要点与 digest 重复,不再叠加)
    recap_html = (f'<details class="blk" id="s1" open><summary><i class="dot"></i>AI 新闻速递<span class="cnt">今日速览</span></summary>'
                  f'<div class="bd adv">{_md_inline(digest) if digest else (_linkify(summary_text) if (summary_text or "").strip() else "")}</div></details>')

    # AI 总结(12-26 拍板:总结整份日报,尾部)
    sum_end_html = ""
    if daily_sum.strip():
        sum_end_html = (f'<details class="blk" id="sz" open><summary><i class="dot" style="background:#5b58eb"></i>AI 总结<span class="cnt">全报总览</span></summary>'
                        f'<div class="bd adv">{_md_inline(daily_sum)}</div></details>')
        toc.append(("AI 总结", 0, "sz"))

    toc_html = "".join(f'<a href="#{aid}">{n}<span>{c}</span></a>' if c else f'<a href="#{aid}">{n}</a>' for n, c, aid in toc)
    chips_html = "".join(f'<a href="#{aid}">{n}</a>' for n, c, aid in toc)

    has_lightbox = any(t.get("rich") for g in (kols or []) for t in g.get("tweets", []))
    n_kol_items = kol_total
    doc = f'''<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>AI 情报早报 {now}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
:root{{--bg:#fafafa;--sf:#ffffff;--tx:#111318;--mu:#5c6470;--bd:#e5e7eb;--ac:#5b58eb;--ac2:#8d8aff;
color-scheme:light}}
*{{margin:0;padding:0;box-sizing:border-box}}
html{{background:var(--bg)}}
body{{font:15px/1.7 'Inter',-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;color:var(--tx);background:var(--bg)}}
.wrap{{max-width:1080px;margin:0 auto}}
.hd{{background:var(--sf);border-bottom:1px solid var(--bd);padding:22px 20px 16px}}
.hd h1{{font-size:21px;font-weight:600;letter-spacing:-.01em}}
.hd .sub{{font-size:13px;color:var(--mu);margin-top:5px}}
.hd .sub b{{color:var(--ac);font-weight:600}}
.chips{{display:none;overflow-x:auto;background:var(--sf);border-bottom:1px solid var(--bd);position:sticky;top:0;z-index:50}}
.chips a{{flex:none;padding:10px 13px;font-size:13px;font-weight:600;color:var(--mu);text-decoration:none;white-space:nowrap}}
.chips a:hover{{color:var(--ac)}}
.chips a+a{{border-left:1px solid var(--bd)}}
.grid{{display:grid;grid-template-columns:216px minmax(0,760px);gap:24px;max-width:1080px;margin:0 auto;padding:18px 20px 40px}}
.toc{{position:sticky;top:16px;align-self:start;padding-top:2px}}
.toc .tl{{font-size:12px;font-weight:600;color:var(--mu);text-transform:uppercase;letter-spacing:.07em;margin-bottom:8px}}
.toc a{{display:flex;justify-content:space-between;padding:7px 10px;border-radius:6px;font-size:13.5px;font-weight:500;color:var(--tx);text-decoration:none}}
.toc a:hover{{background:#f0effd;color:var(--ac)}}
.toc a span{{color:var(--mu);font-weight:600}}
.blk{{background:var(--sf);border:1px solid var(--bd);border-radius:8px;margin-bottom:12px;overflow:hidden;scroll-margin-top:56px}}
.blk>summary{{cursor:pointer;list-style:none;display:flex;align-items:center;gap:8px;padding:12px 16px;font-size:14.5px;font-weight:600}}
.blk>summary::-webkit-details-marker{{display:none}}
.blk>summary::before{{content:"▸";color:var(--mu);font-size:12px}}
.blk[open]>summary::before{{content:"▾"}}
.blk>summary:hover{{background:#f7f7fb}}
.cnt{{margin-left:auto;font-size:13px;font-weight:600;color:var(--mu)}}
.dot{{width:8px;height:8px;border-radius:2px;background:var(--ac);flex:none}}
.bd{{border-top:1px solid var(--bd);padding:6px 16px 14px}}
.row{{display:flex;gap:12px;padding:13px 0;border-bottom:1px solid #f0f1f3}}
.row:last-child{{border-bottom:0}}
.tag{{flex:none;align-self:flex-start;font-size:12px;font-weight:600;border:1px solid;border-radius:3px;padding:1px 7px;margin-top:2px}}
.rb{{min-width:0;flex:1}}
.t{{color:var(--tx);text-decoration:none;font-weight:600;font-size:14.5px;display:block;line-height:1.5}}
.t:hover{{color:var(--ac)}}
.w{{font-size:13px;color:var(--mu);margin:3px 0 4px;line-height:1.6}}
.m{{font-size:13px;color:var(--mu)}}
.m .src,.src{{color:var(--ac);text-decoration:none;font-weight:500;margin-left:10px;white-space:nowrap}}
.src:hover{{text-decoration:underline}}
.adv{{font-size:14.5px;line-height:1.8}}
.adv .lnk{{color:var(--ac);text-decoration:none;font-size:13.5px;font-weight:500}}
.adv .lnk:hover{{text-decoration:underline}}
.advc{{padding:13px 2px;border-bottom:1px solid #f0f1f3}}
.advc:last-child{{border-bottom:0}}
.advc-t{{font-size:14.5px;line-height:1.7}}
.advc-src{{font-size:13px;color:var(--mu);margin-top:5px}}
.advc-src a{{color:var(--ac);text-decoration:none;margin-right:12px;display:inline-block}}
.advc-src a:hover{{text-decoration:underline}}
.bd2{{padding:8px 14px 12px}}
.kgrp{{margin:8px 0}}
.kcard{{border:1px solid var(--bd);border-radius:6px;margin:8px 0;background:var(--sf);overflow:hidden}}
.kcard>summary{{cursor:pointer;list-style:none;padding:11px 14px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}}
.kcard>summary::-webkit-details-marker{{display:none}}
.kcard>summary:hover{{background:#f7f7fb}}
.kt{{font-size:14px;font-weight:600;flex:1;min-width:180px;line-height:1.5}}
.km{{padding:0 14px 8px;font-size:13px;color:var(--mu)}}
.bfull{{max-height:440px;overflow-y:auto;padding:10px 14px 12px;font-size:13.5px;line-height:1.9;border-top:1px dashed var(--bd)}}
.rich{{margin:6px 10px 10px}}
.rich .inner{{padding:2px 6px 14px;border-top:1px solid var(--bd)}}
.rich .sub{{font-size:12.5px;color:var(--mu);margin:8px 0 4px}}
.rich .sub a{{color:var(--ac);text-decoration:none}}
.rich .an{{font-size:13px;padding:6px 0 10px;color:#444}}
.rich h3.hd{{font-size:15px;font-weight:700;margin:14px 0 8px;padding:5px 9px;background:#f4f2f7;border-left:4px solid var(--ac)}}
.rich h4.hd2{{font-size:14px;font-weight:700;margin:12px 0 6px}}
.rich p.pt{{text-indent:2em;margin:0 0 10px;white-space:pre-wrap;word-break:break-word;font-size:13.5px;line-height:1.9;color:#222}}
.rich p.pt b{{color:#000;background:#f5efdc;padding:0 2px}}
.rich p.pt a{{color:var(--ac);text-decoration:none;word-break:break-all}}
.rich p.cmt{{background:#f4f2ec;border-left:3px solid #b0a070;margin:0 0 10px;padding:8px 12px;font-size:13px;color:#3a3a34}}
.rich h4.lblq{{color:#6a5a2a;font-size:12.5px;margin:12px 0 4px}}
.rich figure.infig{{margin:6px 0 14px}}
.rich figure.infig img{{width:100%;height:auto;border:1px solid var(--bd);border-radius:3px;display:block;cursor:zoom-in}}
.rich figure.infig figcaption{{font-size:11.5px;color:var(--mu);margin-top:3px;text-align:center}}
.rich .imgs{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px;margin-top:10px}}
.rich .imgs img{{width:100%;height:auto;border:1px solid var(--bd);border-radius:3px;display:block;cursor:zoom-in}}
.rich details.bks{{background:var(--sf);border:1px solid var(--bd);margin-top:8px;border-radius:4px}}
.rich details.bks>summary{{cursor:pointer;padding:10px 12px;font-weight:700;font-size:14px;list-style:none;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}}
.rich details.bks>summary::-webkit-details-marker{{display:none}}
.rich .tag{{flex:none;font-size:10.5px;font-weight:600;border:1px solid;border-radius:2px;padding:1px 6px}}
.rich .t-c{{color:#7a5b17;border-color:#c9a84c;background:#faf6e8}}
.rich .t-t{{color:#2e5e8a;border-color:#8ab0c9;background:#eef5fa}}
.rich .t-o{{color:#5b6b5b;border-color:#a8b8a8;background:#f0f4ef}}
.rich details.bkf{{margin:4px 0 10px}}
.rich details.bkf>summary{{cursor:pointer;font-size:12.5px;color:var(--mu);list-style:none;padding:4px 0}}
.rich details.bkf>summary::-webkit-details-marker{{display:none}}
footer{{margin-top:26px;color:#8a929b;font-size:12px;text-align:center}}
#lightbox{{display:none;position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:99;align-items:center;justify-content:center;cursor:zoom-out}}
#lightbox img{{max-width:96vw;max-height:96vh}}
@media (max-width:860px){{
.grid{{grid-template-columns:1fr;gap:0;padding:12px 12px 30px}}
.toc{{display:none}}
.chips{{display:flex}}
.hd{{padding:16px 12px 12px}}
.blk{{scroll-margin-top:48px}}
}}
</style></head><body>
<div class="hd"><div class="wrap"><h1>AI 情报早报</h1>
<div class="sub">{now} · 17 源三层漏斗 · 原始 {total_raw or 81} 条 → 精选 <b>{len(items)}</b> 条 · 书签 <b>{n_kol_items}</b> 条 · 全部附原文链接</div></div></div>
<div class="chips"><a href="#s1">速递</a>{chips_html}</div>
<div class="grid">
<nav class="toc"><div class="tl">目录</div><a href="#s1">新闻速递</a>{toc_html}</nav>
<div class="main">
{recap_html}
{advice_html if advice else ''}
{''.join(body)}
{arch_html}
{sum_end_html}
<footer>获客雷达 · 情报版 · 每日 9:00 自动生成 · 网页端可筛可溯</footer>
</div></div>
{_LIGHTBOX_JS if has_lightbox else ''}
</body></html>'''
    return doc


def report_text(imp: int, fail, items: list[dict], radar: str, advice: str = None, summary_text: str = None, leads: list = None, topics: list = None, digest: str = None, daily_sum: str = "", topic_analysis: str = "") -> str:
    """早报纯文本排版(build 与 cron 脚本共用,单一来源)。advice/summary_text 可外部传入避免双烧LLM"""
    from l1_intel import _clean_url
    lines = [f"📡 AI 情报早报 {datetime.now().strftime('%m-%d %H:%M')}",
             f"({len(l1_intel.SOURCES)}源采集{imp}条{' · 失败:'+str(fail) if fail else ' · 全源健康'} → AI 筛出 {len(items)} 条)"]
    if not items and imp > 0:
        lines.append("⚠ 本轮筛选无结果:池子有料但LLM没给出有效输出(可能服务抖动)。当日HTML电子报(reports/)可看已有条目,勿当真空。")
    # 早报封顶:商业档10条+圈内3条(全天多轮判定会累计,文字版挑前排,全部条目看网页端)
    core, insider = _select(items)
    lines[1] = (f"({len(l1_intel.SOURCES)}源采集{imp}条{' · 失败:'+str(fail) if fail else ' · 全源健康'}"
                f" → 今日留用 {len(items)} 条 → 精选 {len(core) + len(insider)} 条入报)")
    # 分类分组(12-08使用要求:一堆链接里找不到):机会→产品→热点,商业价值排序,组内保持LLM价值排序
    for cat, label in (("机会", "── 机会"), ("产品", "── 产品"), ("热点", "── 热点")):
        grp = [x for x in core if _norm_cat(x) == cat]
        if not grp:
            continue
        lines.append(label)
        for x in grp:
            lines.append(f"▸ {x.get('title', '')[:46]}")
            lines.append(f"· {x.get('why', '')[:52]}")
            if x.get("url"):
                lines.append(f"↗ {_clean_url(x['url'])}")
    if len(items) > len(core) + len(insider):
        lines.append(f"(还有 {len(items) - len(core) - len(insider)} 条在当日HTML电子报)")
    if insider:
        lines.append("── 圈内趣闻(不直接生钱,保持手感)")
        for x in insider:
            lines.append(f"▸ {x.get('title', '')[:46]}")
            if x.get("url"):
                lines.append(f"↗ {_clean_url(x['url'])}")
    # GitHub 热点趋势(12-29 新增需求加板):全量Top直出,不走LLM筛
    gh = _github_entries()
    if gh:
        lines.append(f"── 🐙 GitHub 热点趋势(今日Top{len(gh)})")
        for x in gh:
            t = x.get("title", "").replace("GitHub: ", "", 1)
            star = ""
            if " (今日+" in t:
                t, _b = t.split(" (今日+", 1)
                star = _b.rstrip(")")
            repo = t.split(" — ", 1)[0]
            cn = x.get("cn")
            core = f"{repo} — {cn}" if cn else repo
            if star:
                core = f"{core[:74]} · 今日+{star}"
            lines.append(f"▸ {core}")
            if x.get("url"):
                lines.append(f"↗ {_clean_url(x['url'])}")
    # 新LEAD板块(12-09设计决策:线索+获客链接独立成板块,一份早报全部弄到一起)
    if leads is None:
        leads = _lead_entries()
    if leads:
        lines.append(f"── 🎯 新LEAD线索(可直接跟进,{len(leads)}条)")
        for x in leads:
            kw = f"[{x['kw']}] " if x.get("kw") else ""
            lines.append(f"▸ {kw}{x.get('need', '')}")
            if x.get("url"):
                lines.append(f"↗ {_clean_url(x['url'])}")
    if radar.strip():
        lines.append(f"\n🎯 {radar}")
    # AI新闻速递(12-26 改名:旧「今日AI大事速览·AI总结」块只做大事速览;全报总结移交 daily_sum 尾段)
    if digest is None:
        digest = news_digest(core + insider)
    if summary_text is None:
        summary_text = summary(core + insider, radar)
    if digest or (summary_text or "").strip():
        lines.append("── AI新闻速递")
        if digest:
            lines.append(digest.replace("**", ""))  # 文字版不吃markdown,加粗符号剥掉
        if digest and (summary_text or "").strip():
            lines.append("")
        if (summary_text or "").strip():
            lines.append("▸ " + summary_text)
    # 选题雷达(12-10):已下线(12-29 设计决策),文字版不再渲染
    # 书签专栏(12-26 拍板:KOL专栏改「我的X书签新增」):文字版报计数,全文见附件/网页端
    kols = _kol_entries()
    if kols:
        stat = " / ".join(f"{g['sn']} {len(g['tweets'])}条" for g in kols)
        lines.append(f"\n📌 推特专栏(全量保留): {stat} —— 全文见附件")
    # 自媒体推荐选题(12-29 用户终拍板:并回早报单开一栏):结论+3推荐+盘面
    if topic_analysis:
        lines.append(f"\n🎯 自媒体推荐选题:\n{topic_analysis}")
        lines.append("\n(完整声浪与全套开头: 当日HTML电子报选题栏)")
    if advice is None:
        advice = biz_advice(core + insider, radar)
    if advice:
        lines.append(f"\n💡 商业化建议:\n{advice.strip()}")
    # AI 总结(12-26 拍板:总结整份日报,文字版尾部)
    if daily_sum:
        lines.append(f"\n🧠 AI 总结:\n{daily_sum.strip()}")
    # AI总结已上移与速览合并(12-10设计决策),尾部不再渲染
    lines.append("\n(daily-intel-brief | 完整版=当日HTML电子报)")
    return "\n".join(lines)


def _md_inline(s: str) -> str:
    """速览专用渲染:escape后**加粗**→<b>,换行→<br>(12-10使用反馈:成文没换行没加粗=糊一块)"""
    import html as _hh, re as _rr
    s = _hh.escape(s or "")
    s = _rr.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return s.replace("\n", "<br>")


def save_html(items: list[dict], radar: str, advice: str, archive: list = None, summary_text: str = None, leads: list = None, topics: list = None, topic_failed: list = None, kols: list = None, digest: str = "", daily_sum: str = "", topic_analysis: str = "") -> str:
    """落盘电子报 HTML(网页端 /report 与微信文件附件同源),返回绝对路径。
    items=精选集,archive=其余全量(折叠存档区),leads=今日新LEAD(独立板块),topics=选题雷达精选(12-10),kols=书签专栏(12-26),daily_sum=AI总结全报(12-26),topic_analysis=自媒体推荐选题栏(12-29)"""
    import pathlib
    rd = pathlib.Path(__file__).parent / "reports"
    rd.mkdir(exist_ok=True)
    raw_n = sqlite3.connect(ROOT / "leads.sqlite").execute(
        "SELECT COUNT(*) FROM intel_items WHERE first_seen LIKE ? || '%'", (date.today().isoformat(),)).fetchone()[0]
    if summary_text is None:
        summary_text = summary(items, radar)
    p = rd / f"{date.today().isoformat()}.html"
    p.write_text(report_html(items, radar, raw_n, summary_text, advice, topic_analysis=topic_analysis, archive=archive, leads=leads, topics=topics, topic_failed=topic_failed, kols=kols, digest=digest, daily_sum=daily_sum), encoding="utf-8")
    return str(p)


_GH_CACHE: list | None = None


def _github_entries(n: int = 12) -> list[dict]:
    """GitHub 热点趋势板块(12-29 新增需求加板):现场重拉 trending(<5条重试1次,当日 github.com 抽风降级),
    失败再降级读当日库内 github 条目;全量直出**不走 LLM 筛**——趋势给用户自己看,无需AI判价值;
    进程内缓存防文字版/HTML版三版重复拉取。"""
    global _GH_CACHE
    if _GH_CACHE is not None:
        return _GH_CACHE[:n]
    repos: list[dict] = []
    import time as _t
    for _ in range(2):
        try:
            repos = l1_intel.github_trending()
        except Exception:
            repos = []
        if len(repos) >= 5:
            break
        _t.sleep(2)
    if not repos:  # 降级:今早已采集落库的 github 条目(09:00 网络抖动时兜底)
        try:
            import sqlite3 as _sq
            c = _sq.connect(str(ROOT / "leads.sqlite"))
            repos = [{"title": t, "url": u, "meta": "库内降级"} for t, u in c.execute(
                "SELECT title,url FROM intel_items WHERE source='github' AND first_seen LIKE ? ORDER BY rowid DESC LIMIT ?",
                (datetime.now().strftime("%Y-%m-%d") + "%", n))]
            c.close()
        except Exception:
            pass
    _GH_CACHE = repos
    # 12-29 新增需求:每个仓库后补一句中文说明(≤14字,单次LLM批量;失败回落英文描述不炸板块)
    if repos:
        try:
            descs = [x.get("title", "").replace("GitHub: ", "", 1).split(" (今日+")[0] for x in repos]
            prompt = ("把下面每个 GitHub 仓库条目各翻成一句不超过14字的中文短语,直译并点明它是干嘛的,"
                      "严格保持顺序逐行输出,每行一个,不要编号、不要任何前后缀:\n" + "\n".join(descs))
            raw = _chat_strong(prompt, 0.3)
            cns = [l.strip().lstrip("0123456789.、-）) ").strip()
                   for l in raw.strip().splitlines() if l.strip()]
            for x, cn in zip(repos, cns):
                if cn:
                    x["cn"] = cn[:20]
        except Exception:
            pass
    return repos[:n]


def _tikhub_balance() -> float | None:
    """TikHub 余额(12-10):备用通道余额参考,失败返回 None 不炸报"""
    try:
        import urllib.request
        key = (ROOT / "tikhub.key").read_text(encoding="utf-8").strip()
        req = urllib.request.Request(
            "https://api.tikhub.io/api/v1/tikhub/user/get_user_info",
            headers={"Authorization": f"Bearer {key}", "User-Agent": "Mozilla/5.0"})
        d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        return float((d.get("user_data") or {}).get("balance") or 0)
    except Exception:
        return None


def _monid_balance() -> float | None:
    """Monid 余额(12-29 选题雷达主通道):monid balance 无 API 成本,失败返回 None 不炸报"""
    import subprocess, re as _re
    try:
        r = subprocess.run([_dibcfg.cfg("MONID_CLI", "monid"), "balance"],
                           capture_output=True, timeout=30, text=True)
        m = _re.search(r"\$([\d.]+)", r.stdout or "")
        return float(m.group(1)) if m else None
    except Exception:
        return None


def daily_output() -> tuple[str, str]:
    """全管线跑一遍:采集→闸杀抽检(反馈环补词表)→筛选→文字早报+HTML落盘。cron 脚本唯一入口(文字/网页/附件三版同源)"""
    imp, fail = l1_intel.collect()
    # 闸杀抽检属LLM段,三段式纪律(12-13实锤:400把整报带崩,当天早报断供)——抽检失败不炸报
    try:
        audit = l2_intel.gate_audit()  # 先抽检补词,本轮筛选即放行被冤杀条目
    except Exception as e:
        audit = None
        print(f"⚠ 闸杀抽检失败(降级跳过,不影响早报): {str(e)[:120]}")
    items = l2_intel.filter_today()
    radar = radar_stats()
    leads = _lead_entries()  # 今日新LEAD(带获客链接)——文字版+HTML共用一份
    # 自媒体推荐选题(12-29 用户终拍板:并回早报单开一栏):复用选题管线,分析段=结论+3推荐+盘面
    import topic_radar as _tr, topic_report as _treport
    try:
        topic_entries, topic_failed = _tr.collect()
        topic_picks = _tr.judge(topic_entries) if topic_entries else []
        _tr.enrich(topic_picks)
        try:
            _tr.save_picks(topic_picks)  # /topics 驾驶舱同步落库(带热度证据图)
        except Exception:
            pass
        topic_analysis = _treport.analyze(topic_picks) if topic_picks else ""
    except Exception:
        topic_picks, topic_analysis = [], ""
    # 三版一源:精选集+建议+总结只生成一次(旧路径总结烧两次LLM,已并)
    # 12-10:LLM 内容审核(1301)偶发拦截单段,降级不炸整报——建议/总结缺失时报告照出
    core, insider = _select(items)
    sel = core + insider
    kols = _kol_entries()  # 书签专栏原料(12-26):biz_advice 与渲染共用一份
    try:
        advice = biz_advice(sel, radar, kols=kols) if (sel or kols) else ""
    except Exception:
        advice = ""
    if (sel or kols) and not advice.strip():
        # 建议生成失败:重试一轮(同总结的 12-10 修法,不再静默空板块)
        import time as _t
        _t.sleep(3)
        try:
            advice = biz_advice(sel, radar, kols=kols)
        except Exception:
            advice = ""
    try:
        summary_text = summary(sel, radar) if sel else ""
    except Exception:
        summary_text = ""
    if sel and not summary_text.strip():
        # 总结生成失败(LLM 抖动/内容审核):重试一轮,再失败给兜底文案而非空盒子(12-10 用户实锤"总结怎么没了")
        import time as _t
        _t.sleep(3)
        try:
            summary_text = summary(sel, radar)
        except Exception:
            summary_text = ""
        if not summary_text.strip():
            summary_text = "本轮总结生成失败(LLM 服务抖动),条目清单完整不受影响,明日恢复。"
    # 实时新闻速览(12-10新增需求:分析师简报形态,生成一次三版共用;原料=全部留用条目,事实密度排序自动挑硬料)
    digest = news_digest(items)
    # AI 总结(12-26 拍板:总结整份日报,三版共用;失败不炸报)
    try:
        daily_sum = daily_summary(summary_text, advice, sel, kols) if (sel or kols) else ""
    except Exception:
        daily_sum = ""
    text = report_text(imp, fail, items, radar, advice=advice, summary_text=summary_text,
                       leads=leads, digest=digest, daily_sum=daily_sum, topic_analysis=topic_analysis)
    archive = [x for x in items if x not in sel]
    html_path = save_html(sel, radar, advice, archive=archive, summary_text=summary_text,
                          leads=leads, digest=digest, daily_sum=daily_sum, topic_analysis=topic_analysis) if sel else ""
    # 落知识库(12-26 设计决策:每日早报必存 vault):文字版 md 进 vault/早报/,HTML 版只留管线 reports/(Obsidian 不吃 8MB 图文)
    if text.strip():
        try:
            _vault_save_daily(text, html_path)
        except Exception as e:
            print(f"⚠ 早报落知识库失败(不影响微信发送): {str(e)[:120]}")
    if audit:
        text += f"\n\n🔍 {audit}"
    # Monid 余额预警已随选题雷达下线移除(12-29):cron 内已无 Monid 调用,余额不动
    return text, html_path


VAULT_DAILY = Path(_dibcfg.cfg("VAULT_DAILY", str(Path(__file__).parent / "archive")))


def _vault_save_daily(text: str, html_path: str):
    """早报文字版落 Obsidian 库(每日一份 md)+维护目录 README 索引(12-23 落库规矩)。"""
    import re as _re
    VAULT_DAILY.mkdir(parents=True, exist_ok=True)
    d = date.today().isoformat()
    wk = ["一", "二", "三", "四", "五", "六", "日"][date.today().weekday()]
    p = VAULT_DAILY / f"{d}.md"
    # frontmatter + 正文(剥掉微信尾行,知识库版不带推广尾)
    body = _re.sub(r"\n\(获客雷达·情报版 \| 网页端 /report 有排版版\)\s*$", "", text.strip())
    doc = f"""---
date: {d}
weekday: 星期{wk}
type: daily-intel
pipeline: leadgen/intel_daily.py
html: {html_path or '未生成'}
---

# AI 情报早报 {d}（周{wk}）

{body}
"""
    p.write_text(doc, encoding="utf-8")
    # README 索引(滚动窗口 60 天,过期文件仍在目录)
    files = sorted(VAULT_DAILY.glob("????-??-??.md"), reverse=True)[:60]
    lines = [f"- [[{f.stem}]]" for f in files]
    (VAULT_DAILY / "README.md").write_text(
        "# 早报存档\n\n每日 AI 情报早报(文字版),HTML 图文版在 `~/clawd/leadgen/reports/`。\n\n" + "\n".join(lines) + "\n",
        encoding="utf-8")


def build() -> str:
    imp, fail = l1_intel.collect()
    items = l2_intel.filter_today()
    radar = radar_stats()
    return report_text(imp, fail, items, radar)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="真推送(默认打印)")
    ap.add_argument("--collect-only", action="store_true", help="只采集+AI筛选落库,不出早报不推送(UI采集按钮用)")
    a = ap.parse_args()
    if a.collect_only:
        imp, fail = l1_intel.collect()
        items = l2_intel.filter_today()
        print(f"情报采集: 新增{imp}条{' · 失败:'+str(fail) if fail else ' · 全源健康'} | AI筛出 {len(items)} 条(已落库)")
        for x in items:
            print(f"  [{x.get('cat','?')}] {x.get('title','')[:40]}")
    else:
        # 电子报HTML存档+文字输出一次成型(旧路径重复筛两遍烧两次LLM,已并入 daily_output)
        text, html_path = daily_output()
        print(text)
        if html_path:
            print(f"电子报已存: {html_path}")
            print(f"MEDIA:{html_path}")  # 微信适配器会转成文件附件
        if a.send:
            if notify is None:
                print("\n推送: stdout 模式(未配置 notify 通道,由 cron/调度器投递)")
            else:
                ok, detail = notify.send(text)
                print("\n推送:", "✅" if ok else f"❌ {detail[:150]}")
