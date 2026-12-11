"""
main.py —— 后端入口：所有接口都在这一个文件里

运行方式（在有 .venv 的终端里）：
    uvicorn main:app --reload --port 8000
然后浏览器打开 http://127.0.0.1:8000

整个后端只有 5 件事：
    1. 登录（名字 → 拿到一个 token，之后每次请求带着它）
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

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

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

# 班委邀请码：留空 = 不校验（本地演示最省事）；在 .env 里设了 BXZ_COMMITTEE_CODE
# 之后，选“班委”进入就必须填对码，否则一律按同学身份进来。
COMMITTEE_CODE = (os.getenv("BXZ_COMMITTEE_CODE") or "").strip()


@app.on_event("startup")
def on_startup():
    db.init_db()
    scheduler.start()  # 启动后台提醒线程


# ============================ 请求/响应模型 ============================
class LoginIn(BaseModel):
    name: str
    role: str = "student"  # student / committee
    code: str = ""         # 班委邀请码（后端配了才校验）


class ParseIn(BaseModel):
    text: str
    user_id: int | None = None  # 兼容老前端；有 token 时以 token 里的人和为准


class AskIn(BaseModel):
    question: str


class KbIn(BaseModel):
    question: str
    answer: str


class TaskIn(BaseModel):
    user_id: int | None = None
    title: str
    due_at: str | None = None
    notice_id: int | None = None


class TaskUpdate(BaseModel):
    title: str
    due_at: str | None = None


class KbUpdate(BaseModel):
    question: str
    answer: str


class NoticeFixIn(BaseModel):
    """人工修正一条通知的若干字段。

    fields 的 key 只能是 db.FIXABLE_FIELDS 里的那几个；值传 null / 空串 = 清空该字段
    （表示「原文里确实没有这一项」）。未知 key 会被忽略而不是报错——前端将来加字段时
    老后端不至于直接把请求打回来。
    """
    fields: dict = Field(default_factory=dict)
    user_id: int | None = None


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


# ============================ 鉴权 ============================
# 为什么用 Authorization: Bearer 而不是 Cookie：
#   前端是纯静态页 + fetch，加一个请求头最直接，也不用处理跨域 Cookie 的 SameSite。
# 为什么 token 只存摘要：见 db._token_hash —— 库文件被拷走也拿不到能用的凭据。

def _bearer(authorization: str | None) -> str:
    """从 `Bearer xxx` 里取出 token；也容忍前端直接塞裸 token（手测时方便）"""
    raw = (authorization or "").strip()
    if not raw:
        return ""
    parts = raw.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return raw


def current_user(authorization: str | None = Header(default=None)) -> dict:
    """认出请求是谁发的。认不出就 401 —— 所有需要登录的接口都挂这个依赖"""
    user = db.user_by_token(_bearer(authorization))
    if not user:
        raise HTTPException(401, "未登录或登录已过期，请重新输入名字进入")
    return user


def committee_only(user: dict = Depends(current_user)) -> dict:
    """班委专属：改班级资料、发布通知这类动作。同学调用一律 403"""
    if user.get("role") != "committee":
        raise HTTPException(403, "只有班委能修改班级资料（当前身份：同学）")
    return user


def _check_owner(user: dict, uid) -> None:
    """前端如果还带着 user_id，必须和 token 里的人是同一个。

    故意做成“不一致就 403”而不是“悄悄忽略”：改了数字能立刻被挡回来，
    调试时一眼看出是谁在越权，比闷着用 token 里的人生效更容易发现问题。
    """
    if uid is not None and int(uid) != int(user["id"]):
        raise HTTPException(403, "不能操作别人的数据")


def _own_task(task_id: int, user: dict) -> dict:
    """取自己的待办：不存在或不属于自己，统一 404（不告诉对方“这条存在但不是你的”）"""
    task = db.get_task(task_id)
    if not task or int(task["user_id"]) != int(user["id"]):
        raise HTTPException(404, "这条待办不存在")
    return task


# ============================ 接口 ============================
@app.get("/api/health")
def health():
    """健康检查：部署后先访问它，能返回 ok 就说明服务活着"""
    return {"ok": True, "model": llm.MODEL, "has_key": bool(llm.API_KEY)}


@app.post("/api/login")
def login(body: LoginIn):
    """输入名字进入：返回用户信息 + 一个 token。之后所有请求都带这个 token。

    角色怎么定（这是 beta 修的第二件事）：
      · 新用户一律先建成「同学」；
      · 想当班委，后端配了邀请码就必须填对，否则按同学进；
      · 角色只在登录时改，且只有这一处能改——顺手把“重登一次就能把别人降权”的
        老问题一起修了（以前 get_or_create_user 会无条件改角色）。
    """
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "名字不能为空")
    want = "committee" if (body.role or "").strip() == "committee" else "student"

    user = db.get_or_create_user(name)  # 新用户按 student 建，老用户原样取出
    if want != user["role"]:
        if COMMITTEE_CODE and (body.code or "").strip() != COMMITTEE_CODE:
            want = user["role"]  # 码不对：按原来的身份进，不报错（别把同学挡在门外）
        if want != user["role"]:
            user = db.set_user_role(user["id"], want)

    token, expires_at = db.create_session(user["id"])
    return {
        "id": user["id"],
        "name": user["name"],
        "role": user["role"],
        "token": token,
        "expires_at": expires_at,
        "code_required": bool(COMMITTEE_CODE),  # 前端据此提示“班委需要邀请码”
    }


@app.post("/api/logout")
def logout(authorization: str | None = Header(default=None)):
    """退出：把这个 token 作废。旧 token 再拿来用就是 401"""
    return {"ok": True, "revoked": db.revoke_session(_bearer(authorization))}


@app.post("/api/parse")
def parse_notice(body: ParseIn, user: dict = Depends(current_user)):
    """核心接口一：通知原文 → 结构化卡片（要登录，卡片的 created_by 用 token 里的人）"""
    _check_owner(user, body.user_id)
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

    notice_id = db.save_notice(text, fields, overall, result["model"], user["id"])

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
def notices(limit: int = 20, user: dict = Depends(current_user)):
    """通知台账：班级内部信息，登录才能看"""
    return db.list_notices(limit)


@app.put("/api/notices/{notice_id}/fields")
def notice_fix(notice_id: int, body: NoticeFixIn, user: dict = Depends(current_user)):
    """逐字段修正一张卡片：改完立刻落库，并把「模型值 → 人工值」记成一条纠错样本。

    权限：谁解析的谁改；班委可以改班级里的任意一条。
    没变的字段不写库、不记样本——避免“点开看一眼再保存”被当成纠错，把样本稀释掉。
    """
    _check_owner(user, body.user_id)
    notice = db.get_notice(notice_id)
    if not notice:
        raise HTTPException(404, "这条通知不存在")
    if int(notice["created_by"] or 0) != int(user["id"]) and user["role"] != "committee":
        raise HTTPException(403, "只能修正自己解析的通知（班委可以修正班级里的任意一条）")
    try:
        updated, changed = db.update_notice_fields(notice_id, body.fields, user["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {
        "ok": True,
        "notice_id": notice_id,
        "changed": changed,
        "notice": {
            "title": updated["title"],
            "deadline": updated["deadline"],
            "location": updated["location"],
            "action": updated["action"],
            "materials": updated["materials"],
        },
    }


@app.get("/api/corrections/summary")
def corrections_summary(limit: int = 20, user: dict = Depends(committee_only)):
    """纠错样本汇总：模型最常错哪个字段、卡片纠正率现在多少。

    这是「看板缺数据源」那个问题的第一步——纠正率终于有真实分母了，
    不再是 PPT 上写死的 0。
    """
    return db.correction_stats(limit)


@app.get("/api/tasks")
def tasks(user_id: int | None = None, user: dict = Depends(current_user)):
    """我的待办。user_id 还能传，但必须等于 token 里的人"""
    _check_owner(user, user_id)
    return db.list_tasks(user["id"])


@app.post("/api/tasks/{task_id}/done")
def task_done(task_id: int, user: dict = Depends(current_user)):
    _own_task(task_id, user)
    db.finish_task(task_id)
    return {"ok": True}


@app.post("/api/tasks")
def task_create(body: TaskIn, user: dict = Depends(current_user)):
    """手动加入待办：解析完点“加入我的待办”走这里，也可以自己写一句待办"""
    _check_owner(user, body.user_id)
    title = (body.title or "").strip()
    if not title:
        raise HTTPException(400, "待办标题不能为空")
    tid = db.create_task(user["id"], body.notice_id, title, _clean_due(body.due_at))
    return {"ok": True, "id": tid}


@app.put("/api/tasks/{task_id}")
def task_update(task_id: int, body: TaskUpdate, user: dict = Depends(current_user)):
    """编辑待办：改标题、改截止时间（改完旧提醒会被清掉，按新时间重新算）"""
    _own_task(task_id, user)
    title = (body.title or "").strip()
    if not title:
        raise HTTPException(400, "待办标题不能为空")
    db.update_task(task_id, title, _clean_due(body.due_at))
    return {"ok": True}


@app.delete("/api/tasks/{task_id}")
def task_delete(task_id: int, user: dict = Depends(current_user)):
    _own_task(task_id, user)
    db.delete_task(task_id)
    return {"ok": True}


@app.get("/api/reminders")
def reminders(user_id: int | None = None, user: dict = Depends(current_user)):
    """未读提醒。前端每 30 秒调一次，有新提醒就弹提示"""
    _check_owner(user, user_id)
    return db.pending_reminders(user["id"])


@app.post("/api/reminders/{rid}/ack")
def reminder_ack(rid: int, user: dict = Depends(current_user)):
    if not db.ack_reminder(rid, user["id"]):
        raise HTTPException(404, "这条提醒不存在")
    return {"ok": True}


def _degraded_answer(err, hits) -> str:
    """模型挂了时的回答：**先把“这不是模型说的”讲清楚**，再给资料原文。

    beta 要修的问题：原来只写一句“模型暂时不可用”，下面直接跟资料原文，
    看起来还是像回答；而需求里「回答必须带依据」的口径又要求每条回答有出处——
    降级路径既没有依据、又长得像回答，两头都不成立。
    现在开头就标明这是资料原文、不是回答，宁可少说一句，也不让人误以为是模型结论。
    """
    if not hits:
        return (
            f"⚠️ 模型暂时不可用（{err}），班级资料里也没有检索到相关条目。\n"
            "这条建议直接问辅导员或班委，别等模型恢复。"
        )
    body = "\n".join(f"· {h['question']}\n  {h['answer']}" for h in hits)
    return (
        f"⚠️ 模型暂时不可用（{err}）。\n"
        "下面**不是模型给出的回答**，是班级资料原文，请自己核对后使用：\n\n" + body
    )


@app.post("/api/ask")
def ask(body: AskIn, user: dict = Depends(current_user)):
    """核心接口二：班级问答。先检索知识库，再让模型组织语言"""
    q = (body.question or "").strip()
    if not q:
        raise HTTPException(400, "问题不能为空")
    hits = db.search_kb(q, limit=4)
    try:
        answer = llm.answer_question(q, hits)
    except llm.LLMError as e:
        return {"answer": _degraded_answer(e, hits), "sources": hits, "degraded": True, "has_basis": False}
    # 提示词要求结尾标“（依据：班级资料第 N 条）”，但模型偶尔不听话。
    # 这里只如实回报，不替它编一条依据——把“有没有依据”变成前端能显示的事实。
    return {"answer": answer, "sources": hits, "degraded": False, "has_basis": "依据" in answer}


@app.get("/api/kb")
def kb_list(user: dict = Depends(current_user)):
    """班级资料：同学也要能查（问答的依据来源），所以只要求登录、不要求班委"""
    return db.list_kb()


@app.post("/api/kb")
def kb_add(body: KbIn, user: dict = Depends(committee_only)):
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(400, "问题和答案都要填")
    db.add_kb(body.question.strip(), body.answer.strip())
    return {"ok": True}


@app.put("/api/kb/{kid}")
def kb_update(kid: int, body: KbUpdate, user: dict = Depends(committee_only)):
    if not body.question.strip() or not body.answer.strip():
        raise HTTPException(400, "问题和答案都要填")
    db.update_kb(kid, body.question.strip(), body.answer.strip())
    return {"ok": True}


@app.delete("/api/kb/{kid}")
def kb_delete(kid: int, user: dict = Depends(committee_only)):
    db.delete_kb(kid)
    return {"ok": True}


# ============================ 前端页面 ============================
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))
