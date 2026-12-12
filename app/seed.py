"""
seed.py —— 演示用种子数据：5 条通知 / 3 条待办 / 5 条班级问答（beta 冲刺新增）

为什么需要它：
    干净环境（新电脑、新容器、刚删过库）里首屏是空的——发布会一打开就是
    “还没有待办”“班级资料 0 条”，看着像个没做完的半成品。灌一遍种子，
    页面一上来就有内容可讲，也方便新同学第一次打开时先看到“正常状态长什么样”。

用法：
    python seed.py                  # 只补缺的，已有的不重复插（可以反复跑）
    python seed.py --reset          # 先备份、再清空业务数据、然后重灌
    python seed.py --user 王梓瀚     # 把 3 条待办挂到别人名下（默认「李小明」）

⚠️ 待办是有归属人的：种子里那 3 条挂在「李小明」名下。
   登录时输入这个名字才看得到；用别的名字进来看不到——这是鉴权的正常表现，不是 bug。
   演示当天建议就用「李小明」登录，或者用 --user 改成你们主讲人的名字。

日期全部按「今天 +N 天」算，不写死 2026-11-xx。
   写死的话，过两周再跑一遍种子，所有待办都已经过期：待办列表一片红，
   提醒功能一条都演示不出来——而这种问题偏偏要到台上才会发现。
"""
import argparse
import os
import sqlite3
import sys
from datetime import date, timedelta

import backup_db  # 复用备份脚本里的 backup()：同一套路径、同一套“一致快照”逻辑
import db

DEMO_USER = "李小明"

# --reset 要清的表。顺序按“被引用的排后面”，虽然 SQLite 默认不校验外键，按顺序删更稳。
# users 不在里面：清掉账号等于把所有人踢出去，而 reset 的本意只是重灌演示数据。
RESET_TABLES = ("reminders", "corrections", "notice_materials", "tasks", "notices", "kb", "sessions")


def _at(days: int, hh: int = 18, mm: int = 0) -> str:
    """今天 +N 天的 HH:MM，返回后端认的 ISO 形状：2026-12-15T18:00"""
    return f"{(date.today() + timedelta(days=days)).isoformat()}T{hh:02d}:{mm:02d}"


def _md(days: int) -> str:
    """今天 +N 天的中文写法：12月15日（周二）——原文里要这么写，和截止时间才对得上"""
    d = date.today() + timedelta(days=days)
    return f"{d.month}月{d.day}日（周{'一二三四五六日'[d.weekday()]}）"


def notices() -> list:
    """5 条通知。刻意覆盖四种典型形态（有材料/无材料、有地点/线上、单人/全班），
    让「解析结果」页看起来不是同一条通知复制五遍。"""
    return [
        {
            "title": "补办学生证",
            "deadline": _at(3, 18, 0),
            "location": "实验楼A302办公室",
            "materials": ["身份证复印件 1 份", "一寸白底照片 1 张", "补办费 10 元"],
            "action": "在这周五18:00前把三样材料交到实验楼A302办理补办",
            "raw_text": f"""@全体成员 关于补办学生证的通知

学生证丢失或损坏的同学，请于 {_md(3)} 18:00 前，把材料交到实验楼A302办公室。

需要带的材料：
1. 身份证复印件 1 份
2. 一寸白底照片 1 张
3. 补办费 10 元（现金或转账给班长）

3 个工作日后到 A302 领取。逾期不再受理，请相互转告。

—— 辅导员 王老师""",
        },
        {
            "title": "国家励志奖学金材料",
            "deadline": _at(5, 18, 0),
            "location": "实验楼A302办公室",
            "materials": ["成绩单（教务系统打印）", "家庭经济困难证明", "个人申请书（800 字以内）"],
            "action": "准备三份材料在截止前交给学习委员统一汇总",
            "raw_text": f"""【重要】国家励志奖学金材料收集

申请国家励志奖学金的同学，请于 {_md(5)} 18:00 前，把以下材料交到实验楼A302办公室李明老师处：

1. 成绩单（教务系统打印）
2. 家庭经济困难证明
3. 个人申请书（800 字以内）

材料不齐的不予受理，谢谢配合！""",
        },
        {
            "title": "四六级报名",
            "deadline": _at(9, 23, 59),
            "location": "教务系统线上报名",
            "materials": [],
            "action": "在教务系统完成四六级报名并缴费",
            "raw_text": f"""2026 年下半年四六级考试报名开始

报名时间：即日起至 {_md(9)} 23:59。
报名方式：登录教务系统 → 考试报名 → 选择级别 → 在线缴费。
逾期系统自动关闭，不再补报。名额有限，报满即止。""",
        },
        {
            "title": "主题班会",
            "deadline": _at(1, 19, 0),
            "location": "致远楼B205",
            "materials": [],
            "action": "明晚19:00到致远楼B205参加主题班会，准备3分钟发言",
            "raw_text": f"""@全体成员 关于召开主题班会的通知

定于 {_md(1)} 19:00 在致远楼B205 召开“学风建设”主题班会，请全体同学准时参加，
每人准备 3 分钟发言，谈谈本学期的学习计划。

不能到的提前在企业微信向班长请假。""",
        },
        {
            "title": "宿舍安全卫生检查",
            "deadline": _at(2, 20, 0),
            "location": "各班宿舍",
            "materials": [],
            "action": "检查前收拾好宿舍卫生，收好违规电器",
            "raw_text": f"""关于开展宿舍安全卫生检查的通知

学院将于 {_md(2)} 20:00 起对全年级宿舍进行安全卫生检查，重点查：
1. 违规电器（热得快、电煮锅、大功率吹风机）
2. 私拉电线、插线板串联
3. 卫生死角与垃圾堆放

检查结果计入班级考核，请各宿舍提前整理。""",
        },
    ]


# 3 条待办：分别挂在第 1 / 2 / 4 条通知上（第 3、5 条是纯通知，不产生个人待办）
TASKS = [
    ("补办学生证：把三样材料交到 A302", 0),
    ("奖学金：打印成绩单并写 800 字申请书", 1),
    ("班会：准备 3 分钟学习计划发言", 3),
]


def _find_one(sql: str, args: tuple):
    with db.conn() as c:
        return c.execute(sql, args).fetchone()


def _reset_data() -> bool:
    """清空业务数据（保留用户账号）。清之前一定先备份——不可逆操作要留退路"""
    if os.path.exists(db.DB_PATH):
        try:
            dst = backup_db.backup()
            print(f"[reset] 已备份到 {dst}（出问题可以从这里恢复）")
        except Exception as e:  # noqa: BLE001 —— 备份失败就不许清，宁可这次不重置
            print(f"[reset] 备份失败，已中止清库：{e}")
            return False

    with db.conn() as c:
        for t in RESET_TABLES:
            c.execute(f"delete from {t}")
        try:
            # 自增计数器归零：演示时通知/待办从 1 号开始，看着干净
            c.execute("delete from sqlite_sequence")
        except sqlite3.OperationalError:
            pass  # 一张表都没插过时这张表可能不存在，忽略
    print("[reset] 业务数据已清空（用户账号与登录取保留；已登录的页面会掉线，重新输入名字即可）")
    return True


def seed(user_name: str = DEMO_USER, do_reset: bool = False) -> int:
    db.init_db()  # 建表 + 空库时自动种 5 条班级问答（db.seed_kb）

    if do_reset and not _reset_data():
        return 1
    if do_reset:
        db.init_db()  # 清完重来一次：kb 空了，这里会把 5 条问答种回去

    uid = db.get_or_create_user(user_name)["id"]

    # notices() 里的日期是“按今天现算”的，算一次缓存住：
    # 反复调用的话，万一正好跨过午夜，原文和截止时间就会差一天
    items = notices()

    added_n = added_t = 0
    notice_ids = {}
    for n in items:
        row = _find_one("select id from notices where title=? limit 1", (n["title"],))
        if row:
            notice_ids[n["title"]] = row["id"]
            print(f"[跳过] 通知已存在：{n['title']}")
            continue
        fields = {k: n[k] for k in ("title", "deadline", "location", "materials", "action")}
        # 置信度给 0.95、model 标 seed：这是人工录入的，不是模型解析出来的。
        # 演示时被问“这怎么不是模型抽的”，动画一眼就能说清，比含糊过去强。
        notice_ids[n["title"]] = db.save_notice(n["raw_text"], fields, 0.95, "seed（人工录入）", uid)
        added_n += 1
        print(f"[新增] 通知：{n['title']}")

    for title, idx in TASKS:
        row = _find_one("select 1 from tasks where user_id=? and title=? limit 1", (uid, title))
        if row:
            print(f"[跳过] 待办已存在：{title}")
            continue
        notice_id = notice_ids.get(items[idx]["title"])
        due = items[idx]["deadline"]
        db.create_task(uid, notice_id, title, due)
        added_t += 1
        print(f"[新增] 待办：{title}（截止 {due}）")

    kb_count = _find_one("select count(*) as n from kb", ())["n"]
    notice_count = _find_one("select count(*) as n from notices", ())["n"]
    task_count = _find_one("select count(*) as n from tasks where user_id=?", (uid,))["n"]

    print()
    print("=" * 52)
    print(f"完成。本次新增通知 {added_n} 条、待办 {added_t} 条")
    print(f"当前库内：通知 {notice_count} 条 ｜ 待办 {task_count} 条（{user_name}）｜ 班级问答 {kb_count} 条")
    print(f"用「{user_name}」登录就能看到这 3 条待办。")
    print("=" * 52)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="给班小助灌演示用的种子数据")
    ap.add_argument("--reset", action="store_true", help="先备份并清空业务数据，再重灌")
    ap.add_argument("--user", default=DEMO_USER, help=f"3 条待办挂在谁名下（默认 {DEMO_USER}）")
    args = ap.parse_args()
    return seed(args.user.strip() or DEMO_USER, args.reset)


if __name__ == "__main__":
    sys.exit(main())
