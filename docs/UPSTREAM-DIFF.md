# 公开版相对内部上游(私有仓 leadgen)的补丁清单
# 纪律:上游一改,重放本清单再出公开版;上游新耦合点须追加到本表。

| # | 文件 | 内部版 | 公开版 | 理由 |
|---|---|---|---|---|
| 1 | l1_intel.py | 书签目录硬编码 vault 绝对路径 | `_dibcfg.cfg("VAULT_BOOKMARKS","")`,未配置返回空(板块自动隐藏) | 个人数据解耦 |
| 2 | l1_intel.py / topic_radar.py / intel_daily.py | Monid CLI 绝对路径(node 版本绑定) | `cfg("MONID_CLI","monid")`,PATH 解析 | 环境解耦 |
| 3 | topic_radar.py | 业务词池硬编码(AI获客/AI营销/AI变现…) | `cfg("TOPIC_WORDS", 通用示例词)` | 业务资产剥离 |
| 4 | topic_report.py | `sys.path.insert(私有路径)` | 相对 `__file__` | 可移植 |
| 5 | intel_daily.py | LLM key 读宿主 agent 的 env 文件 | `DIB_ENV_FILE` 环境变量 > 仓库 `.env` | 宿主解耦 |
| 6 | intel_daily.py | 早报存档写个人 vault | `cfg("VAULT_DAILY", ./archive)` | 个人数据解耦 |
| 7 | intel_daily.py | `import notify`(宿主推送适配器,强依赖) | try/except 降级,缺模块走 stdout | 宿主解耦 |
| 8 | ui.py | 整个运营驾驶舱(notify/video_digest/l1_tikhub/l3_* 本地模块网) | **不随公开版发布**(v2 候选) | 缩小暴露面 |
| 9 | 全部 | 注释含"用户拍板/用户点名/用户报障"等内部评审用语 | 统一替换为设计决策/新增需求/实测报障 | 语气中性化(技术内容保留) |
| 10 | intel_daily.py / ui.py | 品牌串"获客雷达" | "daily-intel-brief" | 品牌解耦 |
| 11 | deploy/report-retry.py | 绑定 Hermes cron 的 executions/deliveries 库 | 通用 marker-file 模式(`.delivered/<date>`) | 宿主解耦 |
| 12 | classifier.py | LLM key 读宿主 agent env 文件 + `_hermes_key` | `_dibcfg.cfg("GLM_API_KEY")`,BYOK 链保留 | 宿主解耦 |
| 13 | l2_intel.py | 新装机首跑:SELECT llm_cat 先于写回路径的 ALTER → 必炸 | 抽 `_ensure_cols()`,filter_today/gate_audit 入口即调(上游潜伏 bug,公开版 E2E 首装机实锤) | 新装机可用性 |
| 14 | intel_daily.py `_lead_entries` | 缺 llm_judgements 表(获客管线未跑)直接 SQL 炸 | 查 sqlite_master,无表归零(板块自动隐藏) | 可选能力降级 |
| 15 | intel_daily.py 报告文本 | 5 处内部驾驶舱路径引用(/report /topics) | 改指当日 HTML 电子报 | 依赖清理 |
| 16 | 报告尾注 | 品牌串「获客雷达·情报版」 | daily-intel-brief | 品牌解耦 |

## 公开版未带(有意省略)
- ui.py(运营驾驶舱)、notify.py(宿主推送)、video_digest / l1_tikhub / l3_* 私有模块
- 任何 key / sqlite / reports 产物 / 个人词池 / 书签数据(均在 .gitignore 或未拷贝)

## 脱敏安检口径(每次出公开版重扫,零命中才放行)
私有扫描词表存内部维护档(本机用户名/家目录/挂载路径/vault路径/测试手机号/数据库口令——**实值不得写进本公开文件**),
公开仓终扫命令形如:`grep -rn "<私有词表各项>" .` 必须零命中(本文件自身的占位描述除外)。
