#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""选题日报(12-29 设计决策单开):直接说分析和结论,建议今天做自媒体的选题是什么。
独立于商业早报推送;数据=Monid(抖音/小红书/B站)+LLM判断,复用topic_radar管线;
形态=微信文字直达(结论先行+推荐选题带开头写法+分析),热度证据图在 /topics 驾驶舱。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from intel_daily import _chat_strong  # noqa: E402
import topic_radar as tr  # noqa: E402


def analyze(picks: list[dict]) -> str:
    """选题分析段(12-29 用户终拍板:并回早报单开一栏「自媒体推荐选题」):
    结论+推荐3个(分析+开头写法)+盘面分析,300-500字,微信文字形态;LLM失败返回空串。"""
    if not picks:
        return ""
    med = " / ".join(f"{p}≈{tr._fmt_num(v)}" for p, v in tr.MEDIANS.items())
    raw = []
    for i, p in enumerate(picks, 1):
        raw.append(f"{i}.《{p['title'][:40]}》[{p['platform']} 赞{tr._fmt_num(p['digg'])} 藏{tr._fmt_num(p['collect'])}]"
                   f" 开头({p.get('hook_type', '')}):{p.get('hook', '')}")
    voice = " / ".join(f"{k}:" + ";".join(v[:2]) for k, v in tr.VOICE.items())
    prompt = (
        "你是自媒体选题分析师。以下是今日抖音/小红书/B站采集后按热度+上升期筛出的候选选题,"
        f"平台互动中位数:{med}(显著高于中位数=真热)。评论区声浪(观众原话):{voice}\n候选:\n"
        + "\n".join(raw)
        + "\n\n输出(微信消息,克制不加emoji,总300-500字):\n"
        "【结论】一句话:今天最该做的选题是什么、切什么人群、为什么是现在。\n"
        "推荐选题(最多3个,按优先级):每条=选题名+一句分析(热度倍数/评论痛点/竞争空缺,直说为什么值得做)+开头写法怎么用。\n"
        "【分析】3-4句整体盘面:本周什么内容形态在涨、观众在问什么(引声浪原话)、哪类已经饱和别碰。\n"
        "事实只用候选与声浪里有的,不编数据。")
    try:
        return _chat_strong(prompt, 0.4).strip()
    except Exception:
        return ""


def build_report() -> str:
    entries, failed = tr.collect()
    if not entries:
        return ("🎯 今日选题建议:数据线故障(采集0条,失败源:" + ";".join(failed[:2]) +
                ")——选题不受早报影响,明日自动恢复,当天急用可手动点 /topics 生成。")
    picks = tr.judge(entries)
    tr.enrich(picks)
    try:
        tr.save_picks(picks)  # /topics 驾驶舱同步落库(带热度证据图)
    except Exception:
        pass
    if not picks:
        return "🎯 今日选题建议:今日LLM筛选失败,原料已入库,可去 /topics 手动生成。"
    analysis = analyze(picks)
    lines = [f"🎯 今日选题建议 {__import__('datetime').date.today().isoformat()}", "", analysis, ""]
    if not analysis:  # LLM挂了才落保底清单(成功时上面分析段已含推荐选题,不重复)
        for i, p in enumerate(picks[:5], 1):
            lines.append(f"{i}. {p['title'][:44]} [{p['platform']}·赞{tr._fmt_num(p['digg'])}]")
            if p.get("hook"):
                lines.append(f"   开头({p['hook_type']}): {p['hook'][:60]}")
        lines.append("")
    lines.append(f"(声浪: {' / '.join(f'{k} ' + '、'.join(v[:2]) for k, v in tr.VOICE.items()) if tr.VOICE else '今日无'})")
    lines.append("热度证据图与全套开头: /topics")
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_report())
