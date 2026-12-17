"""
db.py —— 数据库（SQLite，零配置，一个文件就是整个数据库）

为什么用 SQLite？
  1. 不用装数据库服务，`import sqlite3` 就有，Python 自带；
  2. 全库就是 app/ 目录下那个 banxiaozhu.db 文件，拷贝走就是备份；
  3. 我们只有一个班几十个人用，SQLite 完全够（每秒几百次读没问题）。
以后要换成 MySQL/PostgreSQL，只改这个文件里的连接方式即可，其它代码不动。
"""
import hashlib
import os
import re
import secrets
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
    materials   TEXT,                              -- 【兼容列】JSON 数组字符串，如 ["身份证复印件"]
                                                   -- 真实数据在 notice_materials 明细表，这里只是镜像，
                                                   -- 保证老版本/回滚后仍能读到材料清单
    action      TEXT,                              -- 需要做什么
    confidence  REAL,                              -- 0~1，模型自评置信度
    model       TEXT,                              -- 用了哪个模型，便于追溯
    created_by  INTEGER,
    created_at  TEXT NOT NULL
);

-- 通知所需材料：一条通知 N 行，一行一项。
-- 以前整串塞在 notices.materials 的 JSON 里，改一项要重写整串、也没法按项统计；
-- 拆成明细行之后可以逐项修改（用户纠错用），序号 idx 就是展示顺序。
CREATE TABLE IF NOT EXISTS notice_materials (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id  INTEGER NOT NULL,
    idx        INTEGER NOT NULL,                   -- 展示顺序，从 1 开始
    name       TEXT NOT NULL,
    UNIQUE(notice_id, idx)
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

-- 会话：登录成功后发一个 token，前端每次请求带在 Authorization 头里。
-- 库里只存 sha256 摘要，不存明文 token——库文件万一被拷走，里面也没有能直接用的凭据。
CREATE TABLE IF NOT EXISTS sessions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

-- 班级知识库：问答用，一条一条「问题-答案」纯文本，不搞向量库
CREATE TABLE IF NOT EXISTS kb (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    question   TEXT NOT NULL,
    answer     TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- 纠错样本：用户把模型的某个字段改掉时记一行。
-- 这不是日志，是**训练/调参素材**：攒够之后能看出模型最常错哪个字段、
-- 错成什么样，也能直接算「卡片纠正率」这个指标——以前这个指标根本没有数据源。
CREATE TABLE IF NOT EXISTS corrections (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    notice_id  INTEGER NOT NULL,
    field      TEXT NOT NULL,                      -- title / deadline / location / materials / action
    old_value  TEXT,                               -- 模型原来给的值（空 = 模型没抽出来）
    new_value  TEXT,                               -- 人工改成什么（空 = 人工判定“原文里没有”）
    user_id    INTEGER,                            -- 谁改的，便于回溯
    created_at TEXT NOT NULL
);

-- 索引：只给真正会扫表的三个查询加，别的不加（索引也占空间、写时还要维护）
-- ① 「我的待办」「扫描待办」都是按 user_id / status 过滤
CREATE INDEX IF NOT EXISTS idx_tasks_user   ON tasks(user_id, status);
-- ② 提醒扫描按 due_at 找未完成待办（没有截止时间的行不进来，用条件索引更小）
CREATE INDEX IF NOT EXISTS idx_tasks_due    ON tasks(due_at) WHERE due_at IS NOT NULL;
-- ③ 前端每 30 秒拉未读提醒：task_id 关联 + acked_at 为空过滤
CREATE INDEX IF NOT EXISTS idx_reminders_ack ON reminders(task_id, acked_at);
-- ④ 材料明细按通知取（新表上的关联查询，不加就是全表扫）
CREATE INDEX IF NOT EXISTS idx_mat_notice   ON notice_materials(notice_id);
-- ⑤ 按 token 认人（每次请求都要查一次，唯一索引即查询索引）
CREATE INDEX IF NOT EXISTS idx_sessions_uid ON sessions(user_id);
-- ⑥ 纠错样本按通知回溯（算某条卡片改过几处）
CREATE INDEX IF NOT EXISTS idx_corr_notice ON corrections(notice_id);
"""

# 提醒的三档提前量（分钟）
REMIND_LEVELS = [
    (24 * 60, "提前1天"),
    (120, "提前2小时"),
    (10, "提前10分钟"),
]

# 登录有效期：一个班几十人、设备换来换去，30 天足够长，过期就要重新输名字
SESSION_DAYS = 30


def conn():
    """拿一个数据库连接。每次用都新开，简单可靠（SQLite 支持多线程各开各的）

    busy_timeout：另一个线程正在写的时候，先等 5 秒再报 "database is locked"。
    扫描线程每 60 秒写一次提醒，和页面的写操作会撞上，这一行就是为它们让路。
    """
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row  # 这样查询结果可以像字典一样 c["name"] 取值
    c.execute("pragma busy_timeout=5000")
    return c


def init_db():
    """初始化：开 WAL + 建表 + 回填老数据 + 种子数据（只在空库时插入示例知识库）"""
    c = conn()
    try:
        # WAL：读不挡写。默认的 rollback journal 下，页面正在读时扫描线程写提醒会互等；
        # 开了 WAL 之后读和写各走各的，几十人的班级完全够用（仍只支持单写者，够用）
        c.execute("pragma journal_mode=WAL")
        c.executescript(SCHEMA)
        _migrate_materials(c)
        c.execute("delete from sessions where expires_at < ?", (now_str(),))  # 顺手清过期会话
        c.commit()  # 迁移是写入，必须显式提交：这里是裸连接，不走 with 的自动 commit
        n = c.execute("select count(*) from kb").fetchone()[0]
    finally:
        c.close()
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


# ---------------- 用户与会话 ----------------
def get_or_create_user(name: str, role: str = "student"):
    """按名字找人，没有就建一个。

    注意：这里**不再顺手改角色**。以前 `get_or_create_user(name, "student")` 会把
    已有的班委降成同学——知道班委名字的人重新登录一次就能把人降权，这是个真洞。
    角色变更现在只有 set_user_role 一条路，由登录接口在核对邀请码之后调用。
    """
    with conn() as c:
        row = c.execute("select * from users where name=?", (name,)).fetchone()
        if row:
            return dict(row)
        cur = c.execute(
            "insert into users(name, role, created_at) values(?,?,?)",
            (name, role, now_str()),
        )
        return {"id": cur.lastrowid, "name": name, "role": role}


def set_user_role(uid: int, role: str):
    """改身份（student / committee）。只允许登录接口在核对过邀请码后调用"""
    role = role if role in ("student", "committee") else "student"
    with conn() as c:
        c.execute("update users set role=? where id=?", (role, uid))
        row = c.execute("select * from users where id=?", (uid,)).fetchone()
    return dict(row) if row else None


def get_user(uid: int):
    with conn() as c:
        row = c.execute("select * from users where id=?", (uid,)).fetchone()
        return dict(row) if row else None


def _token_hash(token: str) -> str:
    """token → 摘要。库里只存这个，泄库也拿不到能直接用的 token"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def create_session(uid: int, days: int = SESSION_DAYS):
    """发一个 token：返回 (token明文, 过期时间)。明文只在这一次返回给前端，库里存摘要"""
    token = secrets.token_urlsafe(32)
    now = datetime.now().replace(microsecond=0)
    expires_at = (now + timedelta(days=days)).isoformat()
    with conn() as c:
        c.execute(
            "insert into sessions(token_hash, user_id, created_at, expires_at) values(?,?,?,?)",
            (_token_hash(token), uid, now.isoformat(), expires_at),
        )
    return token, expires_at


def user_by_token(token: str):
    """按 token 认人。认不出 / 过期 / 被注销都返回 None，调用方统一转 401"""
    token = (token or "").strip()
    if not token:
        return None
    h = _token_hash(token)
    with conn() as c:
        row = c.execute(
            """select u.id, u.name, u.role, s.expires_at
               from sessions s join users u on u.id = s.user_id
               where s.token_hash = ?""",
            (h,),
        ).fetchone()
        if not row:
            return None
        # 两个时间都是同一格式的 ISO 字符串，直接按字符串比大小即可
        if (row["expires_at"] or "") < now_str():
            c.execute("delete from sessions where token_hash=?", (h,))
            return None
        return {"id": row["id"], "name": row["name"], "role": row["role"]}


def revoke_session(token: str):
    """退出登录：把这个 token 作废。别人拿到旧 token 也用不了了"""
    with conn() as c:
        return c.execute("delete from sessions where token_hash=?", (_token_hash(token),)).rowcount


# ---------------- 通知与待办 ----------------
def save_notice(raw_text, fields, confidence, model, uid) -> int:
    items = _clean_materials(fields.get("materials"))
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
                json_dumps(items),  # 兼容镜像；读取以明细表为准
                fields.get("action"),
                confidence,
                model,
                uid,
                now_str(),
            ),
        )
        nid = cur.lastrowid
        _insert_materials(c, nid, items)
        return nid


def get_notice(nid):
    """取一条通知，materials 已经是 list（不再需要调用方自己 json.loads）"""
    with conn() as c:
        row = c.execute("select * from notices where id=?", (nid,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["materials"] = _materials_of(c, nid)
    return d


def set_notice_materials(nid, items):
    """整组替换某条通知的材料清单（纠错用），返回替换后的清单"""
    items = _clean_materials(items)
    with conn() as c:
        _replace_materials(c, nid, items)
    return items


def set_notice_material(nid, idx, name):
    """改单项：idx 从 1 开始；name 传空 = 删掉这一项，后面的序号自动前移。

    逐项改的意义在于不用整体覆盖——模型只错了一条材料时，
    用户改那一行，其它行原样不动。
    """
    name = (name or "").strip()
    with conn() as c:
        items = _materials_of(c, nid)
        i = int(idx or 0)
        if 1 <= i <= len(items):
            if name:
                items[i - 1] = name
            else:
                items.pop(i - 1)
        elif name:  # 越界且非空：当追加
            items.append(name)
        items = _clean_materials(items)
        _replace_materials(c, nid, items)
    return items


# ---------------- 纠错回流 ----------------
# 用户可以改哪些字段。key 和 notices 的列名一致，方便直接拼 SQL。
FIXABLE_FIELDS = ("title", "deadline", "location", "materials", "action")


def _norm_field(field, value):
    """把人工填的值洗成库里该有的形状。

    空串一律当作「清空」（None）：用户把某一格删掉，意思就是「原文里没有这一项」，
    必须真的变成空，而不是存一个空字符串——否则展示层会显示一个看不见的空值，
    统计时也算成“有值”。
    """
    s = ("" if value is None else str(value)).strip()
    if not s:
        return None
    if field == "deadline":
        # 只写了日期（2026-11-09）按当天 23:59 算，和解析提示词里的默认保持一致
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            try:
                dt = datetime.strptime(s, "%Y-%m-%d").replace(hour=23, minute=59)
            except ValueError:
                # 形状对但日期不存在（2026-13-40 / 2026-02-30）。strptime 自己抛的是英文，
                # 直接透给前端会变成一句用户看不懂的报错
                raise ValueError("截止时间格式不对，写成 2026-11-09T20:30 或 11月9日20:30")
        else:
            try:
                dt = datetime.fromisoformat(s)
            except ValueError:
                raise ValueError("截止时间格式不对，写成 2026-11-09T20:30 或 11月9日20:30")
        return dt.replace(second=0, microsecond=0).isoformat(timespec="minutes")
    return s


def norm_deadline(value):
    """对外暴露的截止时间归一化：空 → None（不设截止，也就不提醒）

    为什么单独开一个函数而不是让调用方自己写：
    这条规则（只写日期按当天 23:59）以前在接口层又抄过一份，抄漏了一步，
    于是"卡片里的截止时间是 23:59、待办里的是 00:00"。同一个规则只能有一份实现。
    """
    return _norm_field("deadline", value)


def update_notice_fields(nid, changes, uid=None):
    """逐字段修正一条通知，并把每一处改动记进 corrections。

    返回 (更新后的通知, 真正变了的字段名列表)。
    值没变的字段既不写库也不记样本——用户点开看一眼再保存，不该被算成一次纠错，
    否则纠错样本会被“确认动作”稀释掉，看板上那个纠正率也就没意义了。
    """
    notice = get_notice(nid)
    if not notice:
        return None, []
    changed = []
    now = now_str()
    with conn() as c:
        row = c.execute("select * from notices where id=?", (nid,)).fetchone()
        for field, new in (changes or {}).items():
            if field not in FIXABLE_FIELDS:
                continue
            if field == "materials":
                new_items = _clean_materials(new)
                old_items = _materials_of(c, nid)
                if new_items == old_items:
                    continue
                _replace_materials(c, nid, new_items)
                old_shown, new_shown = "、".join(old_items), "、".join(new_items)
            else:
                new_val = _norm_field(field, new)  # 时间格式不对会抛 ValueError，由接口转 400
                old_val = row[field]
                if (old_val or None) == (new_val or None):
                    continue
                c.execute(f"update notices set {field}=? where id=?", (new_val, nid))
                old_shown, new_shown = old_val, new_val
            c.execute(
                """insert into corrections(notice_id, field, old_value, new_value, user_id, created_at)
                   values(?,?,?,?,?,?)""",
                (nid, field, old_shown, new_shown, uid, now),
            )
            changed.append(field)
    return get_notice(nid), changed


def correction_stats(limit=20):
    """纠错样本汇总：给班委看「模型最常错哪」、给看板算「卡片纠正率」。

    纠正率 = 被改过的通知数 / 总通知数（一条卡片改三处也只算一次“被纠正”），
    和需求里「卡片纠正率 ≤10%」的口径对齐；按字段计数则是另一列，用来看模型短板。
    """
    with conn() as c:
        total = c.execute("select count(*) from corrections").fetchone()[0]
        notice_total = c.execute("select count(*) from notices").fetchone()[0]
        corrected = c.execute("select count(distinct notice_id) from corrections").fetchone()[0]
        by_field = [
            dict(r)
            for r in c.execute(
                "select field, count(*) as n from corrections group by field order by n desc, field"
            ).fetchall()
        ]
        recent = [
            dict(r)
            for r in c.execute(
                """select c.id, c.notice_id, c.field, c.old_value, c.new_value, c.user_id, c.created_at,
                          n.title as notice_title
                   from corrections c left join notices n on n.id = c.notice_id
                   order by c.id desc limit ?""",
                (limit,),
            ).fetchall()
        ]
    return {
        "total": total,
        "notices_total": notice_total,
        "notices_corrected": corrected,
        "rate": round(corrected / notice_total, 4) if notice_total else 0.0,
        "by_field": by_field,
        "recent": recent,
    }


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
        mats = _materials_map(c, [r["id"] for r in rows])
    out = []
    for r in rows:
        d = dict(r)
        # 明细表优先；迁移前的老行没有明细，回退到 JSON 兼容列
        d["materials"] = mats.get(r["id"]) or json_loads(d.get("materials") or "[]")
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
            if now >= due:
                # 已经过期的待办不再补录提醒。否则离线几天再打开，三档会同时炸出来，
                # 屏幕上连滚三条"还有 10 分钟截止"，而那条其实早就过期了
                continue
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


def ack_reminder(rid, uid=None):
    """标记提醒已读。传了 uid 就只允许点掉自己那条（越权时返回 0）"""
    with conn() as c:
        if uid is None:
            cur = c.execute("update reminders set acked_at=? where id=?", (now_str(), rid))
        else:
            cur = c.execute(
                """update reminders set acked_at=?
                   where id=? and task_id in (select id from tasks where user_id=?)""",
                (now_str(), rid, uid),
            )
        return cur.rowcount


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


# 同义扩展：左边是同学可能写的词，右边是班级资料里可能用的说法。
# 只用来「加分」，不用来决定是否命中——否则一个同义词就能把无关条目拉进来。
SYNONYMS = {
    "丢了": ["丢失", "遗失", "找不到", "不见了"],
    "遗失": ["丢了", "丢失", "找不到"],
    "补办": ["重办", "办理", "挂失", "申请补发"],
    "请假": ["休假", "病假", "事假", "请假条"],
    "教室": ["自习室", "空教室"],
    "成绩单": ["成绩证明", "成绩"],
    "四六级": ["四级", "六级", "cet"],
    "宿舍": ["寝室", "住宿"],
    "辅导员": ["班主任"],
    "借用": ["申请", "审批", "使用"],
    "材料": ["证件", "资料"],
}

# 疑问词 / 客套词：每条问题里都有，命中它们不代表相关。
# 比如“转专业要什么材料”里的“什么”会和“奖学金要交什么材料”撞上，
# 去掉这类词才看得出“转专业”才是真正想查的东西。
STOP_TOKENS = {
    "怎么", "么办", "什么", "如何", "哪些", "哪个", "哪里", "多少", "时候",
    "需要", "可以", "请问", "一下", "这个", "那个", "是否", "为什", "么时",
    "我们", "咱们", "知道", "告诉", "有人",
}


def _bigrams(run):
    """一个连续汉字串 → 相邻两字组成的集合（“学生证” → 学生/生证）"""
    if len(run) <= 1:
        return {run} if run else set()
    return {run[i:i + 2] for i in range(len(run) - 1)}


def _tokens(text):
    """粗分词：中文按二元组切，英文/数字按整词。

    为什么不上 jieba：多一个依赖、多一份打包体积，几十条 FAQ 用二元组已经够，
    而且二元组天然能容忍“同学/同学们”这种多字少字的差异。
    """
    s = str(text or "").lower()
    out = set()
    buf = ""
    for ch in s:
        if "\u4e00" <= ch <= "\u9fff":
            buf += ch
            continue
        if buf:
            out |= _bigrams(buf)
            buf = ""
    if buf:
        out |= _bigrams(buf)
    out |= set(re.findall(r"[a-z0-9]{2,}", s))
    return out


def _expand(tokens, question):
    """按 SYNONYMS 给查询补上等价说法（补出来的词只加分，不单独构成命中）"""
    extra = set()
    text = str(question or "")
    for key, alts in SYNONYMS.items():
        if key in text or key in tokens:
            for a in alts:
                extra |= _tokens(a)
    return extra - tokens


def search_kb(question, limit=4, min_score=0.3, min_hits=2):
    """检索班级资料：二元组重合度打分 + 同义扩展，**分数不够就返回空**。

    beta 要修的问题：原来是「查询字符集 ∩ 条目字符集 / 长度」，等于按
    “出现过哪些字”排序，而且永远返回 Top-4——资料里根本没有的问题，
    也会硬塞 4 条无关条目给模型，于是“查不到就说查不到”这句承诺落不了地。
    现在命中不足直接返回 []，提示词里的「（空）」才真正生效。

    命中规则：至少 min_hits 个非疑问词二元组出现在条目里（短问句放宽到 1 个），
    再按 问题字段 1.0 / 答案字段 0.6 的权重算出重合率，低于 min_score 的丢弃。
    """
    q = (question or "").strip()
    if not q:
        return []
    q_tokens = _tokens(q) - STOP_TOKENS
    if not q_tokens:
        return []
    q_ext = _expand(q_tokens, q)
    need = min(min_hits, len(q_tokens))  # “补办”这种两个字的短问句只要求 1 个命中
    full = len(q_tokens) + len(q_ext) * 0.5  # 分母：查询的有效权重

    scored = []
    for item in list_kb():
        head = _tokens(item["question"])
        body = _tokens(item["answer"])
        hits = len(q_tokens & (head | body))
        if hits < need:
            continue
        got = 0.0
        for t in q_tokens:
            got += 1.0 if t in head else (0.6 if t in body else 0.0)
        for t in q_ext:
            got += 0.5 if t in head else (0.3 if t in body else 0.0)
        score = round(got / (full or 1), 4)
        if score < min_score:
            continue
        scored.append((score, item))

    scored.sort(key=lambda x: (-x[0], x[1]["id"]))  # 同分按 id，结果稳定可复现
    return [item for _, item in scored[:limit]]


# ---------------- 材料明细 ----------------
def _clean_materials(raw):
    """把模型给的 / 用户填的材料洗成干净的列表：去空白、去重、保序。

    模型有时返回字符串（"成绩单、照片"）而不是数组，这里一并兼容。
    """
    if isinstance(raw, str):
        raw = re.split(r"[、,，;；\n/]+", raw)
    if not isinstance(raw, (list, tuple, set)):
        return []
    out = []
    for x in raw:
        s = str(x or "").strip().strip("·-—*").strip()
        if s and s not in out:
            out.append(s)
    return out


def _insert_materials(c, notice_id, items):
    for i, name in enumerate(items, 1):
        c.execute(
            "insert or ignore into notice_materials(notice_id, idx, name) values(?,?,?)",
            (notice_id, i, name),
        )


def _replace_materials(c, notice_id, items):
    """明细表整组重写，并把 JSON 兼容列同步成同一份内容"""
    c.execute("delete from notice_materials where notice_id=?", (notice_id,))
    _insert_materials(c, notice_id, items)
    c.execute("update notices set materials=? where id=?", (json_dumps(items), notice_id))


def _materials_of(c, notice_id):
    """取一条通知的材料：明细表优先，没有就回退 JSON 列（老数据）"""
    rows = c.execute(
        "select name from notice_materials where notice_id=? order by idx", (notice_id,)
    ).fetchall()
    if rows:
        return [r["name"] for r in rows]
    row = c.execute("select materials from notices where id=?", (notice_id,)).fetchone()
    return json_loads(row["materials"] or "[]") if row else []


def _materials_map(c, notice_ids):
    """批量取材料，避免列表页 N+1 查询"""
    if not notice_ids:
        return {}
    holes = ",".join("?" * len(notice_ids))
    rows = c.execute(
        f"select notice_id, name from notice_materials "
        f"where notice_id in ({holes}) order by notice_id, idx",
        list(notice_ids),
    ).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["notice_id"], []).append(r["name"])
    return out


def _migrate_materials(c):
    """老库升级：materials 还躺在 notices.materials 的 JSON 列里，启动时一次性搬到明细表。

    幂等：明细表里已有该项的通知会跳过，重复启动不会插重复行。
    """
    rows = c.execute(
        """select n.id, n.materials from notices n
           where n.materials is not null and n.materials <> ''
             and not exists (select 1 from notice_materials m where m.notice_id = n.id)"""
    ).fetchall()
    moved = 0
    for r in rows:
        items = _clean_materials(json_loads(r["materials"] or "[]"))
        if items:
            _insert_materials(c, r["id"], items)
            moved += len(items)
    return moved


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
