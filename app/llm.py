"""
llm.py —— 调 DeepSeek 接口的唯一出口

为什么单独一个文件？
  1. 换模型（豆包、Kimi、通义）只改这里，别的代码不动；
  2. 出问题只有一处要查；
  3. 提示词在 prompts.py，本文件只管“怎么发请求、怎么解析返回值”。
"""
import json
import os
import re

import httpx

import prompts

# key 从环境变量读，绝不写死在代码里（写死会被提交到 git 里泄露）
API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

TIMEOUT = 60  # 秒。模型有时慢，给足时间


class LLMError(Exception):
    """模型调用失败时抛这个，前端会显示友好提示"""


def chat(messages, json_mode=False, temperature=0.2) -> str:
    """最底层：发一次对话请求，返回模型说的话（字符串）"""
    if not API_KEY:
        raise LLMError("没配置 DEEPSEEK_API_KEY，请在 app/.env 里填上你的 key")

    body = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if json_mode:
        # 让模型只能输出 JSON，省掉一堆脏数据清洗逻辑
        body["response_format"] = {"type": "json_object"}

    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            r = client.post(
                f"{BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
    except httpx.HTTPError as e:
        raise LLMError(f"网络请求失败：{e}") from e

    if r.status_code != 200:
        raise LLMError(f"接口返回 {r.status_code}：{r.text[:200]}")

    data = r.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as e:
        raise LLMError(f"接口返回格式异常：{str(data)[:200]}") from e


# ============ 通知解析 ============

FIELDS = ["title", "deadline", "location", "materials", "action"]


def parse_notice(text: str, today: str, weekday: str) -> dict:
    """把通知原文变成结构化字段。返回 {'fields':..., 'confidence':..., 'evidence':..., 'model':...}"""
    raw = chat(
        [
            {"role": "system", "content": prompts.EXTRACT_SYSTEM},
            {"role": "user", "content": prompts.build_extract_user(text, today, weekday)},
        ],
        json_mode=True,
        temperature=0.1,
    )
    data = _loads_json(raw)
    if data is None:
        # 模型偶尔会不听话（返回带 ```json 的文本），先抢救一次，还不行就走规则兜底
        data = _fallback_extract(text)
        used_model = MODEL + "（规则兜底）"
    else:
        used_model = MODEL

    fields = {k: data.get(k) for k in FIELDS}
    if not isinstance(fields.get("materials"), list):
        fields["materials"] = []
    # 只保留原文里真实出现过的 evidence，防止模型编造出处
    evidence = {}
    for k in FIELDS:
        ev = (data.get("evidence") or {}).get(k)
        if isinstance(ev, str) and ev.strip() and ev.strip() in text:
            evidence[k] = ev.strip()
        else:
            evidence[k] = None

    conf = {}
    for k in FIELDS:
        v = (data.get("confidence") or {}).get(k)
        try:
            conf[k] = round(float(v), 2)
        except (TypeError, ValueError):
            conf[k] = 0.0
    return {"fields": fields, "confidence": conf, "evidence": evidence, "model": used_model}


def _loads_json(raw: str):
    """模型返回的文本 → dict。失败返回 None"""
    raw = (raw or "").strip()
    # 去掉可能出现的 ```json ... ``` 包裹
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        # 退一步：从文本里截取第一个 { 到最后一个 }
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(raw[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
        return None


def _fallback_extract(text: str) -> dict:
    """接口挂了/返回脏数据时的兜底：纯正则，保证功能不中断（准确率不如模型，但不会白屏）

    这段代码的价值在于：演示当天网断了，你还能把流程走完。
    """
    deadline = None
    m = re.search(r"(\d{1,2})\s*[月月]\s*(\d{1,2})\s*[日号]", text)
    if m:
        y = re.search(r"(20\d{2})", text)
        year = y.group(1) if y else "2026"
        deadline = f"{year}-{int(m.group(1)):02d}-{int(m.group(2)):02d}T23:59"
    hm = re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})", text)
    if hm and deadline:
        deadline = deadline[:10] + f"T{int(hm.group(1)):02d}:{hm.group(2)}"

    loc = None
    ml = re.search(r"(?:地点|地点是|在|于)\s*[:：]?\s*([\u4e00-\u9fa5A-Za-z0-9]{2,15}(?:楼|室|厅|馆|中心|办公室)[0-9A-Za-z]*)", text)
    if ml:
        loc = ml.group(1)

    materials = re.findall(r"[\u4e00-\u9fa5]{2,10}(?:复印件|原件|照片|证明|申请书|成绩单)", text)

    first = re.split(r"[。！\n]", text.strip())[0]
    return {
        "title": (first[:14] or "未命名通知"),
        "deadline": deadline,
        "location": loc,
        "materials": list(dict.fromkeys(materials))[:6],
        "action": first[:60],
        "confidence": {"title": 0.5, "deadline": 0.4 if deadline else 0, "location": 0.4 if loc else 0,
                       "materials": 0.4 if materials else 0, "action": 0.4},
        "evidence": {"title": None, "deadline": None, "location": None, "materials": None, "action": None},
    }


# ============ 班级问答 ============

def answer_question(question: str, kb_items) -> str:
    return chat(
        [
            {"role": "system", "content": prompts.ASK_SYSTEM},
            {"role": "user", "content": prompts.build_ask_user(question, kb_items)},
        ],
        json_mode=False,
        temperature=0.3,
    ).strip()
