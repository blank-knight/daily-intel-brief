#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""投递兜底看门狗(generic 模式,12-29 随 daily-intel-brief 开源):
你的投递通道(企业微信bot/Telegram bot/邮件网关/cron 邮件…)在成功送达当天早报后
touch .delivered/<date>;本脚本每小时被 cron 调一次,当天没送达就重印当日早报全文
(stdout 交给你的通道重投),送达即静默——早报永远不会因单次投递失败而丢件。
公开版约定:早报文本存档在 archive/YYYY-MM-DD.md,HTML 在 reports/YYYY-MM-DD.html。"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent.parent
TODAY = date.today().isoformat()


def main() -> None:
    marker = ROOT / ".delivered" / TODAY
    if marker.exists():
        return  # 已送达,静默
    md = ROOT / "archive" / f"{TODAY}.md"
    if not md.exists():
        return  # 今日还没生成,轮不到补投
    text = md.read_text(encoding="utf-8").splitlines()
    start = next((i for i, l in enumerate(text) if l.startswith("📡")), 0)
    print("\n".join(text[start:]).strip())
    html = ROOT / "reports" / f"{TODAY}.html"
    if html.exists():
        print(f"MEDIA:{html}")  # 附件行约定:适配器可转文件附件
    sys.exit(0)


if __name__ == "__main__":
    main()
