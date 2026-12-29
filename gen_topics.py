# -*- coding: utf-8 -*-
"""一键生成今日选题(12-12 设计决策:/topics 驾驶舱的数据源)。

链路:采集(TikHub)→ LLM 判定(带中位数锚+开头)→ 抖音热评四象限声浪 → 落库。
零前置:无 CDP/无风控闸(走 TikHub 云端,风险在 TikHub 侧)。
成本 ≈ $0.07/次(3词采集+5条评论+2次LLM)。
被 ui.py 的 /api/run/topic 当任务调,stdout 尾行走任务日志。
"""
from topic_radar import collect, judge, enrich, save_picks

if __name__ == "__main__":
    entries, failed = collect()
    print(f"采集 {len(entries)} 条" + (f" | 单源降级: {'; '.join(failed[:2])}" if failed else ""))
    picks = judge(entries) if entries else []
    print(f"判定出 {len(picks)} 个选题")
    enrich(picks)
    save_picks(picks)
    print(f"今日选题已就绪: {len(picks)} 条已落库,/topics 可看")
    try:
        from video_digest import auto_digest_picks
        rs = auto_digest_picks(picks)
        if rs:
            print(f"联动解读完成 {sum(1 for r in rs if r.get('ok'))}/{len(rs)} 条")
    except Exception as ex:
        print(f"联动解读降级跳过: {type(ex).__name__}")
