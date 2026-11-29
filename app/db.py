"""
db.py —— 数据库（SQLite，零配置，一个文件就是整个数据库）

为什么用 SQLite？
  1. 不用装数据库服务，`import sqlite3` 就有，Python 自带；
  2. 全库就是 app/ 目录下那个 banxiaozhu.db 文件，拷贝走就是备份；
  3. 我们只有一个班几十个人用，SQLite 完全够（每秒几百次读没问题）。
以后要换成 MySQL/PostgreSQL，只改这个文件里的连接方式即可，其它代码不动。
"""
import os
import sys
import sqlite3
from datetime import datetime, timedelta


def _base_dir():
    """数据库文件放哪：打包成 exe 后跟 exe 走，源码运行时跟 db.py 走"""
    if getattr(sys, "frozen", False):          # PyInstaller 打包后为 True
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


# 数据库文件放在上面那个目录；
# 如果用 Docker 跑，会被环境变量 BXZ_DB_DIR 改到 /app/data（对应宿主机的挂载目录）
_DB_DIR = os.getenv("BXZ_DB_DIR") or _base_dir()
os.makedirs(_DB_DIR, exist_ok=True)
DB_PATH = os.path.join(_DB_DIR, "banxiaozhu.db")

# 建表语句：一次写清楚所有表，重复执行也不会报错（IF NOT EXISTS）
SCHEMA = """
-- 用户：一个人一行，role 区分普通同学和班委
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    role       TEXT NOT NULL DEFAULT 'student',   -- student / committee
    created_at TEXT NOT NULL
);

-- 通知：一次解析产生一条，raw_text 是原文，后面所有字段都能点回来看原文
CREATE TABLE IF NOT EXISTS notices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_text    TEXT NOT NULL,
    title       TEXT,
    deadline    TEXT,                              -- ISO 时间字符串，如 2026-11-10T18:00
    location    TEXT,
    materials   TEXT,                              -- JSON 数组字符串，如 ["身份证复印件"]
    action      TEXT,                              -- 需要做什么
    confidence  REAL,                              -- 0~1，模型自评置信度
    model       TEXT,                              -- 用了哪个模型，便于追溯
    created_by  INTEGER,
    created_at  TEXT NOT NULL
);

-- 待办：从通知里生成，一条待办属于一个人
CREATE TABLE IF NOT EXISTS tasks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    notice_id  INTEGER,
    title      TEXT NOT NULL,
    due_at     TEXT,                               -- ISO 时间，可空（没有截止时间）
    status     TEXT NOT NULL DEFAULT 'todo',       -- todo / done
    created_at TEXT NOT NULL,
    done_at    TEXT
);

-- 提醒记录：定时任务扫出来的提醒，前端每 30 秒取一次
CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL,
    level      TEXT NOT NULL,                      -- 提前1天 / 提前2小时 / 提前10分钟
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL,
    acked_at   TEXT,                               -- 用户点掉的时间，空=还没看过
    UNIQUE(task_id, level)                         -- 同一条待办的同一档提醒只发一次
);

-- 班级知识库：问答用，一条一条「问题-答案」纯文本，不搞向量库
CREATE TABLE IF NOT EXISTS kb (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    question   TEXT NOT NULL,
    answer     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# 提醒的三档提前量（分钟）
REMIND_LEVELS = [
    (24 * 60, "提前1天"),
    (120, "提前2小时"),
    (10, "提前10分钟"),
]


def conn():
    """拿一个数据库连接。每次用都新开，简单可靠（SQLite 支持多线程各开各的）"""
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row  # 这样查询结果可以像字典一样 c["name"] 取值
    return c


def init_db():
    """初始化：建表 + 种子数据（只在空库时插入示例知识库）"""
    with conn() as c:
        c.executescript(SCHEMA)
        n = c.execute("select count(*) from kb").fetchone()[0]
    if n == 0:
        seed_kb()


def seed_kb():
    """预置几条班级常见问答，让问答功能一启动就有东西可答"""
    items = [
        ("学生证丢了怎么补办？",
         "先到学院教务办公室（实验楼 A302）开《补办学生证申请》，需要交：身份证复印件 1 份、"
         "一寸白底照片 1 张、补办费 10 元。3 个工作日后到 A302 领取。"),
        ("请假怎么走流程？",
         "1 天内：企业微信找辅导员报备即可；1~3 天：填写《请假申请表》交辅导员签字；"
         "3 天以上：辅导员签字后交学院教务（实验楼 A302）审批。病假需附校医院证明。"),
        ("国家励志奖学金要交什么材料？",
         "成绩单（教务系统打印）、家庭经济困难证明、个人申请书（800 字以内）、"
         "大一学年无违纪证明。交给班级学习委员统一汇总，截止时间以每年通知为准。"),
        ("教室怎么借用？",
         "在教务系统「教室借用申请」里填用途、时间、人数，提交后由学院审批，"
         "审批通过后打印借用单交物业。提前 2 个工作日申请。"),
        ("四六级成绩单丢了怎么办？",
         "登录中国教育考试网（cet.neea.edu.cn）→ 成绩查询 → 申请成绩证明，"
         "可选择电子版或邮寄纸质版，电子版免费。"),
    ]
    now = now_str()
    with conn() as c:
        for q, a in items:
            c.execute("insert into kb(question, answer, created_at) values(?,?,?)", (q, a, now))


def now_str():
    """当前时间字符串（秒级精度），全项目统一用它写时间"""
    return datetime.now().replace(microsecond=0).isoformat()


# ---------------- 用户 ----------------
def get_or_create_user(name: str, role: str = "student"):
    with conn() as c:
        row = c.execute("select * from users where name=?", (name,)).fetchone()
        if row:
            if role and row["role"] != role:  # 允许切换身份（演示方便）
                c.execute("update users set role=? where id=?", (role, row["id"]))
                row = c.execute("select * from users where id=?", (row["id"],)).fetchone()
            return dict(row)
        cur = c.execute(
            "insert into users(name, role, created_at) values(?,?,?)",
            (name, role, now_str()),
        )
        return {"id": cur.lastrowid, "name": name, "role": role}


def get_user(uid: int):
    with conn() as c:
        row = c.execute("select * from users where id=?", (uid,)).fetchone()
        return dict(row) if row else None


# ---------------- 通知与待办 ----------------
def save_notice(raw_text, fields, confidence, model, uid) -> int:
    with conn() as c:
        cur = c.execute(
            """insert into notices(raw_text, title, deadline, location, materials, action,
                                   confidence, model, created_by, created_at)
               values(?,?,?,?,?,?,?,?,?,?)""",
            (
                raw_text,
                fields.get("title"),
                fields.get("deadline"),
                fields.get("location"),
                json_dumps(fields.get("materials") or []),
                fields.get("action"),
                confidence,
                model,
                uid,
                now_str(),
            ),
        )
        return cur.lastrowid


def create_task(uid, notice_id, title, due_at):
    with conn() as c:
        cur = c.execute(
            "insert into tasks(user_id, notice_id, title, due_at, status, created_at) values(?,?,?,?, 'todo', ?)",
            (uid, notice_id, title, due_at, now_str()),
        )
        return cur.lastrowid


def list_notices(limit=20):
    with conn() as c:
        rows = c.execute("select * from notices order by id desc limit ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["materials"] = json_loads(d.get("materials") or "[]")
        out.append(d)
    return out


def list_tasks(uid):
    with conn() as c:
        rows = c.execute(
            "select * from tasks where user_id=? order by (due_at is null), due_at, id desc", (uid,)
        ).fetchall()
    return [dict(r) for r in rows]


def finish_task(tid):
    with conn() as c:
        c.execute("update tasks set status='done', done_at=? where id=?", (now_str(), tid))


def get_task(tid):
    with conn() as c:
        row = c.execute("select * from tasks where id=?", (tid,)).fetchone()
    return dict(row) if row else None


def update_task(tid, title, due_at):
    """改标题 / 改截止时间。due_at 传空表示清空时间（清空后就不再提醒）

    改了时间要把这个待办已生成的提醒删掉，否则旧的提醒会一直留着，
    新的时间也不会再生成（同一档只生成一次）。
    """
    with conn() as c:
        c.execute("update tasks set title=?, due_at=? where id=?", (title, due_at or None, tid))
        c.execute("delete from reminders where task_id=?", (tid,))


def delete_task(tid):
    """删待办，连带删掉它已生成的提醒和挂着的通知关联"""
    with conn() as c:
        c.execute("delete from reminders where task_id=?", (tid,))
        c.execute("delete from tasks where id=?", (tid,))


# ---------------- 提醒 ----------------
def scan_reminders():
    """核心提醒逻辑：扫一遍所有未完成待办，到点就生成提醒记录（同一档只生成一次）

    每 60 秒被 scheduler.py 调用一次。
    """
    now = datetime.now()
    created = 0
    with conn() as c:
        tasks = c.execute(
            "select * from tasks where status='todo' and due_at is not null and due_at <> ''"
        ).fetchall()
        for t in tasks:
            try:
                due = datetime.fromisoformat(t["due_at"])
            except ValueError:
                continue  # 时间格式不对就跳过，不让整个扫描挂掉
            for minutes, label in REMIND_LEVELS:
                trigger_at = due - timedelta(minutes=minutes)
                if now < trigger_at:
                    continue  # 还没到这一档
                exists = c.execute(
                    "select 1 from reminders where task_id=? and level=?", (t["id"], label)
                ).fetchone()
                if exists:
                    continue
                when = due.strftime("%m-%d %H:%M")
                content = f"【{label}】{t['title']}（截止 {when}）"
                c.execute(
                    "insert into reminders(task_id, level, content, created_at) values(?,?,?,?)",
                    (t["id"], label, content, now_str()),
                )
                created += 1
    return created


def pending_reminders(uid):
    """某人还没看过的提醒"""
    with conn() as c:
        rows = c.execute(
            """select r.*, t.title as task_title, t.due_at
               from reminders r join tasks t on t.id = r.task_id
               where t.user_id = ? and r.acked_at is null
               order by r.id desc limit 20""",
            (uid,),
        ).fetchall()
    return [dict(r) for r in rows]


def ack_reminder(rid):
    with conn() as c:
        c.execute("update reminders set acked_at=? where id=?", (now_str(), rid))


# ---------------- 知识库 ----------------
def list_kb():
    with conn() as c:
        rows = c.execute("select * from kb order by id").fetchall()
    return [dict(r) for r in rows]


def add_kb(question, answer):
    with conn() as c:
        c.execute("insert into kb(question, answer, created_at) values(?,?,?)", (question, answer, now_str()))


def update_kb(kid, question, answer):
    with conn() as c:
        c.execute("update kb set question=?, answer=? where id=?", (question, answer, kid))


def delete_kb(kid):
    with conn() as c:
        c.execute("delete from kb where id=?", (kid,))


def search_kb(question, limit=4):
    """最朴素的检索：按问题的字/词重合度打分，取前几条塞进提示词。

    没有向量库、没有 embedding——一个班几十条 FAQ，这样最省事也够用。
    """
    q = set(question)
    scored = []
    for item in list_kb():
        text = item["question"] + item["answer"]
        score = len(q & set(text)) / (len(q) + 1)
        scored.append((score, item))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


# ---------------- 小工具 ----------------
def json_dumps(obj):
    import json

    return json.dumps(obj, ensure_ascii=False)


def json_loads(s):
    import json

    try:
        return json.loads(s)
    except Exception:
        return []
