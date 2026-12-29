# daily-intel-brief

**One AI-curated business intelligence brief in your messenger, every morning.**

![demo](assets/demo.png)

Every day at 09:00 this pipeline collects ~150+ items from 18 free sources (Hacker News,
GitHub Trending, Zhihu, 36kr, QbitAI, Medium, The Verge, Reddit, YouTube, Bing News …),
runs an LLM filter over them (keep / drop / categorize / one-line why), and renders a
single brief in three synchronized formats: plain text for IM push, a self-contained
HTML "newspaper" as attachment, and a web archive. Optional columns: GitHub trending
(with per-repo Chinese one-liners), your own bookmark digest, and a
"content-creator topic picks" section with hooks and audience-voice quotes.

Total running cost: **< $0.05/day** (LLM calls only; every data source is free or has a
free tier). Zero third-party Python dependencies — stdlib only.

```
18 sources ──collect──> 150+ items ──LLM filter──> ~40 kept ──select──> ~11 in brief
                                                                      │
                              text (IM push) ◄────────────────────────┤ three formats,
                              HTML newspaper (file attachment) ◄───────┤ one data source
                              web archive (/archive/YYYY-MM-DD.md) ◄───┘
```

## What the brief looks like

```
📡 AI 情报早报 12-29
(18 sources, 150+ items → 40 kept → 11 in brief)
── 机会        …money-making signals
── 产品        …product launches worth watching
── 热点        …news you should know
── 圈内趣闻    …insider chatter
── 🐙 GitHub 热点趋势   …today's trending repos, one-line Chinese description, stars/day
── 📌 书签专栏  …your own bookmarks digest (optional)
🎯 自媒体推荐选题 …today's top-3 content topics, why, and opening hooks (optional)
💡 商业化建议  …3 actionable plays
🧠 AI 总结     …whole-brief summary
```

Every kept item carries: title, one-line why-it-matters, source link. Every dropped
item is still queryable in the SQLite store with its rejection reason.

## Quick start

```bash
git clone https://github.com/blank-knight/daily-intel-brief && cd daily-intel-brief
cp .env.example .env            # then fill GLM_API_KEY (any OpenAI-compatible GLM key)
python3 intel_daily.py          # generates today's brief to stdout + reports/YYYY-MM-DD.html
```

Schedule it (cron):

```
0 9 * * *  cd /path/to/daily-intel-brief && python3 intel_daily.py >> cron.log 2>&1
0 10-23 * * * cd /path/to/daily-intel-brief && python3 deploy/report-retry.py   # delivery watchdog
```

`deploy/report-retry.py` implements the **delivery-retry pattern**: if the 09:00 push
fails (dead session, offline bot, whatever), an hourly watchdog re-prints the brief
until your delivery channel touches `.delivered/<date>` on success. Nothing is ever
silently lost. See `docs/architecture.md`.

## Optional capabilities (auto-enabled when configured, silently skipped otherwise)

| Feature | Config | Without it |
|---|---|---|
| Douyin / XHS / Reddit / YouTube collection | `MONID_CLI` (any Monid CLI install) | other 14 sources still run |
| Backup paid channel | `TIKHUB_KEY_FILE` | Monid failures degrade gracefully |
| Bookmark digest column | `VAULT_BOOKMARKS` | column hidden |
| Topic picks wording | `TOPIC_WORDS` | sensible defaults |

## Design decisions worth stealing

- **Three formats, one source of truth** — text/HTML/archive rendered from the same
  data pass; no drift between what's pushed and what's archived.
- **Incremental LLM filtering** — each item is judged exactly once (`llm_cat` column);
  re-runs only judge the newly collected. Re-running mid-day costs a few LLM calls,
  not the whole pipeline.
- **Median-anchored "real heat" detection** — topic picks must exceed platform
  interaction medians to count as trending; one viral outlier can't skew the day.
- **Audience voice quotes** — comment sections are clustered into
  question/complaint/recommendation/want-more quadrants and quoted verbatim, so the
  topic picks are grounded in what viewers actually say.
- **Every source degrades independently** — a single dead source prints one line in
  the failure list and the brief still ships.

## Repo layout

```
l1_intel.py     collection: 18 sources, retry, dedupe, SQLite store
l2_intel.py     LLM filter: 4-tier classification + hard keyword gate + anti-hallucination clamp
                 + audit spot-check (re-judge dropped items, measure false kills)
classifier.py   provider picker: GLM / DeepSeek / any OpenAI-compatible key, BYOK via product_config.yaml
intel_daily.py  rendering: text/HTML/archive, business advice, AI summary (daily_output)
topic_radar.py  content-creator line: collect → judge → comment-voice enrich
topic_report.py topic analysis writer (conclusion + top-3 picks + market read)
gen_topics.py   one-shot topic regeneration
deploy/         cron wrappers + delivery-retry watchdog
docs/           architecture notes + upstream diff record
```

## License

MIT. The daily output you generate is yours.
