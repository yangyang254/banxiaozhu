"""db 的行为用例：提醒扫描的幂等、改期后清旧提醒、检索阈值

跑法（在 app 目录下）：
    python -m pytest tests/test_db.py -v

每个用例都用自己的临时库（monkeypatch 换掉 db.DB_PATH 再 init_db 建表），
绝不会写到 app 目录下那份演示用的 banxiaozhu.db。

这三组都是“错了不会报错、只会安静地错”的类型，所以尤其需要测：
提醒重复弹、改了时间却不再提醒、资料里没有却硬塞一条给模型。
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import db  # noqa: E402


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    """一份全新的库：建表 + 5 条种子问答（init_db 在空库时会灌进去）"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    return db


def _due_in(minutes):
    """距现在 N 分钟的截止时间。取 5 分钟：三档提醒（1天/2小时/10分钟）都已到点"""
    return (datetime.now() + timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


def test_扫描提醒只生成一次(fresh):
    uid = fresh.get_or_create_user("测试同学")["id"]
    fresh.create_task(uid, None, "交学生证复印件", _due_in(5))

    first = fresh.scan_reminders()
    second = fresh.scan_reminders()

    assert first == 3   # 三档全部到点
    assert second == 0  # 扫描每 60 秒一次，同一档只能生成一条，否则越滚越多
    with fresh.conn() as c:
        rows = c.execute("select level from reminders").fetchall()
    assert {r["level"] for r in rows} == {"提前1天", "提前2小时", "提前10分钟"}


def test_过期的待办不再补录提醒(fresh):
    """离线几天再打开时，三档会同时炸出来——屏幕上连滚三条「还有 10 分钟截止」，
    而那条其实早就过期了。过期任务一条提醒都不该补"""
    uid = fresh.get_or_create_user("测试同学")["id"]
    fresh.create_task(uid, None, "早就过期的任务", _due_in(-120))
    assert fresh.scan_reminders() == 0


def test_改时间后旧提醒被清空并能重新提醒(fresh):
    """改了截止时间却不删旧提醒，是这个功能最容易出的错：
    旧提醒一直亮着（内容还是老时间），新时间到点却不会再生成第二条。"""
    uid = fresh.get_or_create_user("测试同学")["id"]
    tid = fresh.create_task(uid, None, "交学生证复印件", _due_in(5))
    assert fresh.scan_reminders() == 3

    fresh.update_task(tid, "交学生证复印件（改到明早）", _due_in(5))

    with fresh.conn() as c:
        left = c.execute("select count(*) from reminders where task_id=?", (tid,)).fetchone()[0]
    assert left == 0                  # 旧档位清干净
    assert fresh.scan_reminders() == 3  # 新时间重新到点，不是“删了就再也不提醒”


def test_检索把最相关的一条排在最前(fresh):
    rows = fresh.search_kb("学生证丢了怎么补办")
    assert rows, "种子问答里就有这条，不该查不到"
    assert "学生证" in rows[0]["question"]


def test_资料里没有的问题返回空(fresh):
    """beta 的核心修复：以前无论如何都返回 Top-4，模型只能硬答，
    “查不到就说查不到”这句承诺落不了地。"""
    assert fresh.search_kb("量子纠缠的退相干时间是多少") == []
    assert fresh.search_kb("怎么") == []  # 全是疑问词，去掉后没有有效查询词


def test_只靠疑问词撞上的问题不算命中(fresh):
    """「转专业要什么材料」与「奖学金要交什么材料」只共享「什么 / 材料」，
    这类词在该命中时必须被过滤掉，否则随便问什么都能捞回一条。"""
    assert fresh.search_kb("转专业要什么材料") == []


def test_空库检索返回空(monkeypatch, tmp_path):
    """一条资料都没灌时不能凭空答，提示词里的「（空）」才真正生效"""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "empty.db"))
    with db.conn() as c:
        c.executescript(db.SCHEMA)  # 只建表，不灌种子（init_db 才会灌）
    assert db.search_kb("学生证丢了怎么补办") == []
