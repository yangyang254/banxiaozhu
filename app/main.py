"""
main.py —— 后端入口：所有接口都在这一个文件里

运行方式（在有 .venv 的终端里）：
    uvicorn main:app --reload --port 8000
然后浏览器打开 http://127.0.0.1:8000

整个后端只有 5 件事：
    1. 登录（其实就是输入名字）
    2. 解析通知 → 生成结构化卡片 + 待办
    3. 查待办 / 点完成
    4. 取提醒（后台线程已经生成好了，这里只负责读）
    5. 班级问答（查知识库 → 让模型组织语言）
"""
import config

config.load_env()  # 必须在 import llm 之前：llm 在导入时就读 os.environ 了

import os
import sys
from datetime import datetime

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
import llm
import scheduler


def _res_dir():
    """静态文件在哪：打包后 PyInstaller 会把它们解压到 sys._MEIPASS"""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.abspath(__file__))


STATIC = os.path.join(_res_dir(), "static")

app = FastAPI(title="班小助 BanXiaoZhu", version="0.1.0")

# 字段的中文名，前端显示用
FIELD_LABELS = {
    "title": "事项",
    "deadline": "截止时间",
    "location": "地点",
    "materials": "所需材料",
    "action": "要做的事",
}
WEEKDAY_CN = "一二三四五六日"


@app.on_event("startup")
def on_startup():
    db.init_db()
    scheduler.start()  # 启动后台提醒线程


# ============================ 请求/响应模型 ============================
class LoginIn(BaseModel):
    name: str
    role: str = "student"  # student / committee


class ParseIn(BaseModel):
    text: str
    user_id: int


class AskIn(BaseModel):
    question: str


class KbIn(BaseModel):
    question: str
    answer: str


class TaskIn(BaseModel):
    user_id: int
    title: str
    due_at: str | None = None
    notice_id: int | None = None


class TaskUpdate(BaseModel):
    title: str
    due_at: str | None = None


class KbUpdate(BaseModel):
    question: str
    answer: str


def _clean_due(value):
    """校验 '2026-11-08T18:00' 这种时间；空字符串表示不设截止时间（就不提醒了）"""
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        datetime.fromisoformat(raw)
    except ValueError:
        raise HTTPException(400, "截止时间格式不对，应该是 2026-11-08T18:00 这样")
    return raw


# ============================ 接口 ============================
@app.get("/api/health")
def health():
    """健康检查：部署后先访问它，能返回 ok 就说明服务活着"""
    return {"ok": True, "model": llm.MODEL, "has_key": bool(llm.API_KEY)}


@app.post("/api/login")
def login(body: LoginIn):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "名字不能为空")
    return db.get_or_create_user(name, body.role)


@app.post("/api/parse")
def parse_notice(body: ParseIn):
    """核心接口一：通知原文 → 结构化卡片 + 自动建一条待办"""
    text = (body.text or "").strip()
    if len(text) < 4:
        raise HTTPException(400, "通知太短了，至少贴一句话进来")

    now = datetime.now()
    try:
        result = llm.parse_notice(text, now.strftime("%Y-%m-%d"), WEEKDAY_CN[now.weekday()])
    except llm.LLMError as e:
        # 模型挂了也不白屏：走规则兜底
        print("[解析] 模型失败，转规则兜底：", e, flush=True)
        result = {
            "fields": llm._fallback_extract(text),
            "confidence": {"title": 0.4, "deadline": 0.4, "location": 0.4, "materials": 0.4, "action": 0.4},
            "evidence": {},
            "model": "规则兜底（模型不可用）",
        }
        result["fields"] = {k: result["fields"].get(k) for k in llm.FIELDS}

    fields = result["fields"]
    conf = result["confidence"]
    ev = result["evidence"]

    # 整体置信度 = 关键字段（事项/截止/地点）的平均值
    key_confs = [conf.get("title", 0), conf.get("deadline", 0), conf.get("location", 0)]
    overall = round(sum(key_confs) / len(key_confs), 2)

    notice_id = db.save_notice(text, fields, overall, result["model"], body.user_id)

    title = (fields.get("title") or text[:14]).strip()
    due_at = fields.get("deadline")

    # 给前端整理成“一行一个字段”的形式，并标出低置信度
    rows = []
    for key, label in FIELD_LABELS.items():
        value = fields.get(key)
        if isinstance(value, list):
            value = "、".join(value) if value else None
        c = conf.get(key, 0)
        rows.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "confidence": c,
                "need_confirm": (c < config.CONF_THRESHOLD) or (value is None),
                "evidence": ev.get(key),
            }
        )

    return {
        "notice_id": notice_id,
        # 不自动建待办了：前端点“加入我的待办”才会建，这里只给建议值
        "suggest": {"title": title, "due_at": due_at},
        "overall_confidence": overall,
        "need_confirm": overall < config.CONF_THRESHOLD,
        "model": result["model"],
        "fields": rows,
    }


@app.get("/api/notices")
def notices(limit: int = 20):
    return db.list_notices(limit)


@app.get("/api/tasks")
def tasks(user_id: int):
    return db.list_tasks(user_id)


@app.post("/api/tasks/{task_id}/done")
def task_done(task_id: int):
    db.finish_task(task_id)
    return {"ok": True}


@app.post("/api/tasks")
def task_create(body: TaskIn):
    """手动加入待办：解析完点“加入我的待办”走这里，也可以自己写一句待办"""
    title = (body.title or "").strip()
    if not title:
        raise HTTPException(400, "待办标题不能为空")
    tid = db.create_task(body.user_id, body.notice_id, title, _clean_due(body.due_at))
    return {"ok": True, "id": tid}


@app.put("/api/tasks/{task_id}")
def task_update(task_id: int, body: TaskUpdate):
    """编辑待办：改标题、改截止时间（改完旧提醒会被清掉，按新时间重新算）"""
    if not db.get_task(task_id):
        raise HTTPException(404, "这条待办不存在")
    title = (body.title or "").strip()
    if not title:
        raise HTTPException(400, "待办标题不能为空")
    db.update_task(task_id, title, _clean_due(body.due_at))
    return {"ok": True}


@app.delete("/api/tasks/{task_id}")
def task_delete(task_id: int):
    if not db.get_task(task_id):
        raise HTTPException(404, "这条待办不存在")
    db.delete_task(task_id)
    return {"ok": True}


@app.get("/api/reminders")
def reminders(user_id: int):
    """未读提醒。前端每 30 秒调一次，有新提醒就弹提示"""
    return db.pending_reminders(user_id)


@app.post("/api/reminders/{rid}/ack")
def reminder_ack(rid: int):
    db.ack_reminder(rid)
    return {"ok": True}


@app.post("/api/ask")
def ask(body: AskIn):
    """核心接口二：班级问答。先检索知识库，再让模型组织语言"""
    q = (body.question or "").strip()
    if not q:
        raise HTTPException(400, "问题不能为空")
    hits = db.search_kb(q, limit=4)
    try:
        answer = llm.answer_question(q, hits)
    except llm.LLMError as e:
        return {"answer": f"模型暂时不可用（{e}）。下面是班级资料原文，供你参考：\n" +
                          "\n".join(f"· {h['question']}：{h['answer']}" for h in hits),
                "sources": hits}
    return {"answer": answer, "sources": hits}


@app.get("/api/kb")
def kb_list():
    return db.list_kb()


@app.post("/api/kb")
def kb_add(body: KbIn):
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(400, "问题和答案都要填")
    db.add_kb(body.question.strip(), body.answer.strip())
    return {"ok": True}


@app.put("/api/kb/{kid}")
def kb_update(kid: int, body: KbUpdate):
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(400, "问题和答案都要填")
    db.update_kb(kid, body.question.strip(), body.answer.strip())
    return {"ok": True}


@app.delete("/api/kb/{kid}")
def kb_delete(kid: int):
    db.delete_kb(kid)
    return {"ok": True}


# ============================ 前端页面 ============================
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))
