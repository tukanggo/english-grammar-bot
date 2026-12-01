import os
import re
import sys
import json
import time
import datetime
from google import genai
from google.genai.errors import ServerError, ClientError

# ===== 设置 =====
DOCS_DIR = "docs"          # 网页读取的数据（公开）
EXPORT_DIR = "exports"     # 每日 Excel
LOG_DIR = "logs"           # 运行记录
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash")
DRY_RUN = os.environ.get("DRY_RUN") == "1"   # 预演：只生成和校验，不写任何文件
MAX_RETRIES = 3
RETRY_WAIT = 30
RETRY_CODES = (429, 500, 503)                 # 只有这些错误值得重试
EXPECTED_QUESTIONS = 30

FILE_PATTERN = re.compile(r"^grammar_(\d{4}-\d{2}-\d{2})\.json$")
SG_TZ = datetime.timezone(datetime.timedelta(hours=8))   # 新加坡 / 北京时间


def today_str():
    return datetime.datetime.now(SG_TZ).strftime("%Y-%m-%d")


# ===== 文件工具 =====
def save_json(path, data):
    """先写临时文件再替换，避免写到一半崩溃留下半个文件。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def append_history(today, status, topic, message):
    """把每次运行的结果记到 logs/run_history.json，供以后统计成功率。"""
    if DRY_RUN:
        return
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, "run_history.json")
        history = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                history = json.load(f)
        history.append({
            "date": today,
            "time": datetime.datetime.now(SG_TZ).strftime("%H:%M:%S"),
            "status": status,
            "topic": topic,
            "message": message,
        })
        save_json(path, history[-200:])
    except Exception as e:
        print(f"警告: 写入运行记录失败（不影响主流程）: {e}")


def fail(today, message, topic=None):
    """出错就大声退出：退出码 1，GitHub 里会显示红色失败。"""
    print(f"❌ {message}")
    append_history(today, "failed", topic, message)
    sys.exit(1)


# ===== 主题去重 =====
def recent_topics(folder, exclude_date, n=14):
    if not os.path.isdir(folder):
        return []
    topics = []
    for f in sorted(os.listdir(folder), reverse=True):
        m = FILE_PATTERN.match(f)
        if not m or m.group(1) == exclude_date:
            continue
        try:
            with open(os.path.join(folder, f), encoding="utf-8") as fh:
                t = json.load(fh).get("topic")
        except (OSError, json.JSONDecodeError):
            continue
        if t:
            topics.append(t)
        if len(topics) >= n:
            break
    return topics


# ===== 校验 =====
def validate(data):
    if not isinstance(data, dict):
        return False, "返回内容不是 JSON 对象"
    if not str(data.get("topic", "")).strip():
        return False, "缺少 topic"
    if not str(data.get("teaching_notes", "")).strip():
        return False, "缺少 teaching_notes"
    qs = data.get("questions")
    if not isinstance(qs, list) or len(qs) != EXPECTED_QUESTIONS:
        count = len(qs) if isinstance(qs, list) else "无"
        return False, f"题目数量是 {count}，不是 {EXPECTED_QUESTIONS}"
    for i, q in enumerate(qs, 1):
        if not isinstance(q, dict):
            return False, f"第 {i} 题格式不对"
        opts = q.get("options") or {}
        if q.get("id") != i:
            return False, f"第 {i} 题编号不对"
        if q.get("type") != "multiple_choice":
            return False, f"第 {i} 题不是单选题"
        if set(opts) != {"A", "B", "C", "D"}:
            return False, f"第 {i} 题选项不完整"
        if q.get("answer") not in opts:
            return False, f"第 {i} 题答案不在选项里"
        if not q.get("question") or not q.get("explanation"):
            return False, f"第 {i} 题缺少题目或解析"
    return True, "ok"


# ===== 解析 AI 返回 =====
def extract_json(raw_text):
    text = raw_text.strip()
    if text.startswith("```"):
        parts = text.split("```")
        text = parts[1] if len(parts) > 1 else text
        if text.startswith("json"):
            text = text[4:]
    text = text.strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        text = text[start:end + 1]
    return json.loads(text)


# ===== 提示词 =====
def build_prompt(today, avoid_text):
    return f"""
    今天是 {today}。你是一位深谙中小学英语教学规律（Primary 4 - Secondary 5 / 7-18 岁）的顶级英语教学专家与考纲分析师。
    请为中小学生设计一套全新的、兼顾**基础巩固与中小学考纲进阶**的综合语法试题与讲义，总计 30 道题。

    【核心要求】：
    1. **主题精选与梯度设计**：
       - 今天的日期是 {today}。请从中小学核心语法库（如：时态与语态、非谓语动词、情态动词、比较级/最高级、定语/状语从句、主谓一致、倒装句等）中精选一个主题。
       - 最近已经出过这些主题，请选择一个不同的主题：{avoid_text}
       - 30 道题目必须体现**难度梯度**：Q1-Q15 适合 Primary 4-6（小学中高年级基础与进阶），Q16-Q30 适合 Form 1-5 / Secondary（中学高阶与考纲压轴）。

    2. **中小学友好型教学笔记 (teaching_notes)**：
       - 用生动有趣、通俗易懂且条理清晰的语言写一段 250-400 字的“今日语法大讲堂”。
       - 必须包含：
         1) 【核心概念】：用小学生也能听懂的比喻或一句话总结解释该语法。
         2) 【口诀/公式】：给出清晰易记的语法结构公式或记忆口诀。
         3) 【避坑指南】：指出中小学生在考试中最常犯的 2-3 个典型错误。
         4) 【经典例句】：提供 3 个带有情景感的中英文对照例句。

    3. **题型要求**：
       - 30 道题全部是单选题（type 固定为 multiple_choice），不要出填空题。
       - 每题恰好 4 个选项 A、B、C、D，answer 必须是其中一个字母。
       - 正确答案 A、B、C、D 要大致均匀分布，不要集中在某一个字母。

    4. **严格的 JSON 输出规范**：
       必须严格只输出一个合法的 JSON 对象（绝对不要包裹在 ```json 代码块中），结构设计如下：
    {{
      "date": "{today}",
      "target_audience": "Primary & Secondary School (Ages 9-17)",
      "topic": "今天的中小学核心语法专项名称",
      "teaching_notes": "1. 核心概念：...\\n2. 语法公式与口诀：...\\n3. 中小学生易错点：...\\n4. 经典例句：...",
      "questions": [
        {{
          "id": 1,
          "level": "Primary (P4-P6)",
          "type": "multiple_choice",
          "question": "适合小学的题目文本...",
          "options": {{
            "A": "选项A",
            "B": "选项B",
            "C": "选项C",
            "D": "选项D"
          }},
          "answer": "B",
          "explanation": "通俗易懂的解析，指出语法考点..."
        }},
        {{
          "id": 16,
          "level": "Secondary (Form 1-5)",
          "type": "multiple_choice",
          "question": "适合中学的进阶题目文本...",
          "options": {{
            "A": "选项A",
            "B": "选项B",
            "C": "选项C",
            "D": "选项D"
          }},
          "answer": "C",
          "explanation": "针对中学生的考点拆解解析..."
        }}
      ]
    }}

    5. 确保 JSON 格式完全正确，防止截断，所有题目加起来正好 30 道，id 从 1 连续编号到 30。
    """


# ===== 调用 Gemini（只对该重试的错误重试）=====
def call_gemini(client, prompt):
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            print(f"正在请求 Gemini API 生成教学内容与新题 (尝试第 {attempt} 次)...")
            response = client.models.generate_content(model=MODEL, contents=prompt)
            return response.text or ""
        except (ServerError, ClientError) as e:
            code = getattr(e, "code", None)
            if code not in RETRY_CODES or attempt == MAX_RETRIES:
                raise
            print(f"遇到 {code}，等待 {RETRY_WAIT} 秒后重试...")
            time.sleep(RETRY_WAIT)
    return ""


# ===== 索引 =====
def build_index(folder):
    dates = []
    for filename in os.listdir(folder):
        m = FILE_PATTERN.match(filename)
        if m:
            dates.append(m.group(1))
    dates.sort(reverse=True)
    return dates


# ===== Excel 导出（失败不影响主流程）=====
def export_excel(data, today):
    try:
        import pandas as pd
    except ImportError:
        print("提示: 未安装 pandas/openpyxl，跳过 Excel 导出")
        return
    try:
        os.makedirs(EXPORT_DIR, exist_ok=True)
        rows = [{
            "id": q["id"],
            "level": q.get("level", ""),
            "question": q["question"],
            "A": q["options"]["A"],
            "B": q["options"]["B"],
            "C": q["options"]["C"],
            "D": q["options"]["D"],
            "answer": q["answer"],
            "explanation": q["explanation"],
        } for q in data["questions"]]
        path = os.path.join(EXPORT_DIR, f"grammar_{today}.xlsx")
        pd.DataFrame(rows).to_excel(path, index=False)
        print(f"已导出 Excel: {path}")
    except Exception as e:
        print(f"警告: Excel 导出失败（不影响主流程）: {e}")


# ===== 主流程 =====
def generate_daily_grammar():
    today = today_str()
    mode = "（预演模式：不会写入任何文件）" if DRY_RUN else ""
    print(f"开始执行 {today} 的语法生成与教学任务... {mode}")

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        fail(today, "未检测到 GEMINI_API_KEY")

    client = genai.Client(api_key=api_key)

    topics = recent_topics(DOCS_DIR, today)
    avoid_text = "、".join(topics) if topics else "无"
    prompt = build_prompt(today, avoid_text)

    try:
        raw_text = call_gemini(client, prompt)
    except Exception as e:
        fail(today, f"调用 Gemini 失败: {e}")

    if not raw_text.strip():
        fail(today, "Gemini 返回了空内容")

    try:
        data = extract_json(raw_text)
    except Exception as e:
        fail(today, f"JSON 解析失败: {e}")

    ok, msg = validate(data)
    if not ok:
        fail(today, f"校验失败: {msg}", data.get("topic") if isinstance(data, dict) else None)

    data["date"] = today   # 以脚本日期为准
    topic = data["topic"]
    if topic in topics:
        print(f"提醒: 主题「{topic}」最近已经出过")

    if DRY_RUN:
        print(f"✅ 预演成功：主题「{topic}」，共 {len(data['questions'])} 题，未写入任何文件")
        return

    os.makedirs(DOCS_DIR, exist_ok=True)
    save_json(os.path.join(DOCS_DIR, f"grammar_{today}.json"), data)
    save_json(os.path.join(DOCS_DIR, "latest.json"), data)
    save_json(os.path.join(DOCS_DIR, "days_index.json"), build_index(DOCS_DIR))

    export_excel(data, today)
    append_history(today, "success", topic, f"{len(data['questions'])} 题")
    print(f"✅ 成功生成并归档 {today} 的全部数据与索引！主题: {topic}")


if __name__ == "__main__":
    generate_daily_grammar()
