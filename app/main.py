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

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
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
    """校验并归一化截止时间；空字符串表示不设截止时间（就不提醒了）

    真正的规则在 db.norm_deadline（只写日期按当天 23:59、统一成 yyyy-mm-ddThh:mm）。
    这里只做一件事：把它的 ValueError 翻成 400。
    以前这里自己抄了一份"只校验不改写"，于是卡片存 23:59、待办存 00:00，
    同一条通知在两个界面显示不同的截止时刻——这种错演示时一眼看不出来。
    """
    try:
        return db.norm_deadline(value)
    except ValueError as e:
        raise HTTPException(400, str(e))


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


# 图片上传上限：5 MB 装得下任何一张手机截图（实际一般 200 KB ~ 2 MB）。
# 两个作用：① 不把几十 MB 的原图读进内存；② base64 会膨胀到 4/3，5 MB 编码后约 6.7 MB，
# 离接口 48 MiB 的请求体上限还差得远，留足余量给提示词和其它字段。
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_MB = MAX_IMAGE_BYTES // 1024 // 1024


def _parse_and_save(text: str, user: dict) -> dict:
    """一段通知原文 → 结构化卡片，并落库。文字入口和图片入口共用这一段。

    为什么抽成函数：截图识别出来的文字必须走和手动粘贴**完全同一条**链路。
    两套代码各写一遍，迟早会出现“粘贴的会校验出处、截图的不会”这种差异，
    而这种差异在演示里表现为“同一个通知，两种结果”，最难解释。
    """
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


@app.post("/api/parse")
def parse_notice(body: ParseIn, user: dict = Depends(current_user)):
    """核心接口一：通知原文 → 结构化卡片（要登录，卡片的 created_by 用 token 里的人）"""
    _check_owner(user, body.user_id)
    text = (body.text or "").strip()
    if len(text) < 4:
        raise HTTPException(400, "通知太短了，至少贴一句话进来")
    return _parse_and_save(text, user)


@app.post("/api/parse-image")
async def parse_image(
    file: UploadFile = File(...),
    ocr_only: bool = Form(False),
    user: dict = Depends(current_user),
):
    """核心接口一的图片入口：截图 → 文字 → 同一套解析。

    为什么中间要落一层“文字”而不是让模型直接吐字段：
      解析的全部价值在出处校验——字段必须能在原文里逐字核到。直接出字段就没有
      “原文”可比，校验等于被拆掉；而且识错一个字，用户连错在哪都看不见。
      转过一次文字，既保住了校验，也让用户能看懂“机器到底读到了什么”。

    降级策略（这是清单里标的熔断点，所以每一步都得有退路）：
      · 太大 / 格式不认 → 413 / 415，前端立刻提示，不浪费一次模型调用
      · 识图失败 / 超时 → HTTP 200 + degraded=true + 一句人话，
        前端把提示显示出来、让用户直接粘贴文字，流程照走不误
      · 认出的文字不足 4 字（图里只有表情）→ 同样按降级处理

    为什么降级用 200 而不是 5xx：/api/ask 的降级也是 200 + degraded，
    前端只需要判断一个布尔量，不用为“我没崩但你得手动补一下”写错误分支。
    """
    # 不需要 _check_owner：这个入口不接收 user_id，卡片归属一律取 token 里的人

    # 多读 1 字节：够判断是不是超限，又不会把超大文件整个吃进内存
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if not data:
        raise HTTPException(400, "这张图片是空的，换一张试试")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, f"图片超过 {MAX_IMAGE_MB} MB，请先压缩或只截通知那一块")

    # 按文件内容判断格式：用户把 png 改名成 jpg 很常见，信扩展名会做出模型认不出的请求
    mime = llm.sniff_image_mime(data)
    if mime == "image/heic":
        raise HTTPException(415, "iPhone 的 HEIC 格式模型不认，请先在相册里转成 JPG 再传")
    if mime is None:
        raise HTTPException(415, "只认 PNG / JPG / WebP / GIF 四种图片，请截图后直接粘贴")

    try:
        # 这里自己再 strip 一次，不依赖被调函数“已经处理过”：
        # 下面要靠长度判断“图里到底有没有字”，前后空白会让空结果蒙混过关
        text = (llm.image_to_text(data, mime) or "").strip()
    except llm.LLMError as e:
        print("[识图] 失败，转手动输入：", e, flush=True)
        return {
            "degraded": True,
            "ocr_text": "",
            "ocr_model": llm.VISION_MODEL,
            "message": f"自动识图没成功（{e}）。可以点图片另存后手动粘贴文字，功能完全一样。",
        }

    if len(text) < 4:
        return {
            "degraded": True,
            "ocr_text": text,
            "ocr_model": llm.VISION_MODEL,
            "message": "这张图里没认出足够的文字（可能只截到了表情或头像），请直接粘贴通知内容。",
        }

    if ocr_only:
        # 给前端“先展示识别结果、用户确认后再解析”的两步交互用：
        # 这一步不落库、不建通知，用户点确认才会走 /api/parse
        return {"degraded": False, "ocr_text": text, "chars": len(text), "ocr_model": llm.VISION_MODEL}

    card = _parse_and_save(text, user)
    card["degraded"] = False
    card["ocr_text"] = text          # 让用户看得见“机器读到了什么”，也为后面行内修正留参照
    card["ocr_model"] = llm.VISION_MODEL
    return card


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
