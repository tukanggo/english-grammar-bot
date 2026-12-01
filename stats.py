import os
import re
import json
from collections import Counter

DOCS_DIR = "docs"
HISTORY_FILE = os.path.join("logs", "run_history.json")
PATTERN = re.compile(r"^grammar_(\d{4}-\d{2}-\d{2})\.json$")

topics = Counter()
answers = Counter()
levels = Counter()
days = 0

if not os.path.isdir(DOCS_DIR):
    print(f"找不到 {DOCS_DIR} 文件夹，请在项目根目录运行")
    raise SystemExit(1)

for f in sorted(os.listdir(DOCS_DIR)):
    if not PATTERN.match(f):
        continue
    try:
        with open(os.path.join(DOCS_DIR, f), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        print(f"跳过无法读取的文件: {f}")
        continue
    days += 1
    topics[data.get("topic", "未知")] += 1
    for q in data.get("questions", []):
        answers[q.get("answer", "?")] += 1
        levels[q.get("level", "?")] += 1

print(f"共 {days} 天的数据\n")

print("主题出现次数（多的在前）:")
for t, c in topics.most_common():
    print(f"  {c} 次  {t}")

total = sum(answers.values())
if total:
    print(f"\n答案分布（共 {total} 题，理想是各约 25%）:")
    for k in sorted(answers):
        print(f"  {k}: {answers[k]} 题 ({answers[k] / total:.0%})")

print("\n难度分布:")
for k, c in levels.most_common():
    print(f"  {k}: {c} 题")

if os.path.exists(HISTORY_FILE):
    try:
        with open(HISTORY_FILE, encoding="utf-8") as fh:
            history = json.load(fh)
        status = Counter(h.get("status") for h in history)
        n = len(history)
        print(f"\n运行记录（共 {n} 次）:")
        for k, c in status.items():
            print(f"  {k}: {c} 次 ({c / n:.0%})")
        failures = [h for h in history if h.get("status") == "failed"][-5:]
        if failures:
            print("  最近的失败原因:")
            for h in failures:
                print(f"    {h.get('date')} {h.get('message')}")
    except (OSError, json.JSONDecodeError):
        print("\n运行记录文件无法读取")
else:
    print("\n还没有运行记录（logs/run_history.json）")
