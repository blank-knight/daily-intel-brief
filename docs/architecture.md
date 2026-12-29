# Architecture notes

## Data flow

```
l1_intel.collect()          18 sources → intel_items (SQLite, URL-unique, llm_cat NULL)
l2_intel.filter_today()     incremental: only NULL items → LLM 4-tier (机会/产品/热点/圈内/无关)
                            + hard keyword gate + sensitive-word block + anti-hallucination clamp
                            + audit spot-check (re-judge 20 dropped items, measure false kills)
intel_daily.daily_output()  select ~11 → render text + HTML + archive (one pass)
                            + biz advice (LLM) + daily summary (LLM) + news digest (LLM)
topic_radar (optional)      Douyin/XHS/Bilibili collection → median-anchored judge →
                            comment-voice enrich (4 quadrants) → topic_report.analyze (LLM)
```

## The delivery-retry pattern

Push channels fail. Session-scoped IM bots (WeChat work bots, personal assistants)
fail *predictably*: they cannot push until the user has sent at least one message
that day. So a 09:00 push into a cold session dies silently.

Fix: an hourly watchdog (`deploy/report-retry.py`) re-prints today's brief until the
delivery channel confirms success (marker file `.delivered/<date>`). Worst case
latency: 1 hour after the channel becomes pushable. Cost: one stat() per hour.

## Cost model

- Free: all RSS/API sources, Bilibili, GitHub trending, Bing News.
- LLM: ~20-40 calls/day (filter + digest + advice + summary + topic analysis) —
  on a GLM flash-tier key this rounds to zero; on frontier models budget ~$0.10/day.
- Optional paid: Monid endpoints for Douyin/XHS (~$0.05/day full run).

## Conventions

- `MEDIA:<path>` as the last stdout line = file attachment convention for IM adapters.
- `archive/YYYY-MM-DD.md` = canonical text of record for each day.
- `reports/YYYY-MM-DD.html` = self-contained HTML newspaper (no external assets).
- Incremental re-runs are safe: SQLite URL-uniqueness + llm_cat caching.
