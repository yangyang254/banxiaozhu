"""接口层用例：入参校验（400）、鉴权分支（401/403/404）、时间归一化

跑法（在 app 目录下）：
    python -m pytest tests/test_api.py -v

三条约定：
  · 模型一律打桩（monkeypatch llm.chat），用例不联网、不花钱、CI 里也稳；
  · 每条用例各用一份临时库（monkeypatch db.DB_PATH + init_db），不碰演示库；
  · 不用 `with TestClient(...)`：那会触发 startup 里的 scheduler.start()，
    给整个测试会话留一个每 60 秒扫库的后台线程，日志里全是噪音。
"""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import db  # noqa: E402
import llm  # noqa: E402
import main  # noqa: E402

NOTICE_TEXT = "【教务通知】请于11月4日前把学生证复印件、一寸照片交到实验楼A302办公室。"

# 模型会返回的东西。出处全部能在 NOTICE_TEXT 里逐字找到，
# 这样“解析”用例测的是接口装配，而不是又测一遍出处校验（那是 test_parse.py 的活）。
_PAYLOAD = {
    "title": "补办学生证",
    "deadline": "2026-11-04T23:59",
    "location": "实验楼A302",
    "materials": ["学生证复印件", "一寸照片"],
    "action": "11月4日前把学生证复印件、一寸照片交到实验楼A302办公室",
    "confidence": {"title": 0.9, "deadline": 0.9, "location": 0.9, "materials": 0.8, "action": 0.85},
    "evidence": {
        "title": "学生证",
        "deadline": "11月4日前",
        "location": "实验楼A302办公室",
        "materials": "学生证复印件",
        "action": "11月4日前把学生证复印件、一寸照片交到实验楼A302办公室",
    },
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setattr(main, "COMMITTEE_CODE", "")  # 别被本机 .env 里的邀请码影响用例
    monkeypatch.setattr(llm, "chat", lambda *a, **k: json.dumps(_PAYLOAD, ensure_ascii=False))
    db.init_db()
    c = TestClient(main.app)
    yield c
    c.close()


def _token(client, name, role="student"):
    r = client.post("/api/login", json={"name": name, "role": role})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def _parse(client, headers, text=NOTICE_TEXT):
    r = client.post("/api/parse", json={"text": text}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- 入参校验：改之前最容易被绕过的地方 ----------------
@pytest.mark.parametrize("text", ["交材料", "   ", ""])
def test_正文太短或为空返回400(client, text):
    """3 个字、纯空白、空串都该挡住；否则模型拿半句话也能编出一张像样的卡片"""
    h = _token(client, "李小明")
    r = client.post("/api/parse", json={"text": text}, headers=h)
    assert r.status_code == 400
    assert "太短" in r.json()["detail"]


def test_建待办标题为空返回400(client):
    h = _token(client, "李小明")
    r = client.post("/api/tasks", json={"title": "   "}, headers=h)
    assert r.status_code == 400
    assert "标题" in r.json()["detail"]


def test_建待办时间格式非法返回400(client):
    """时间写错要让用户当场知道，而不是存进去到点不提醒——那种错演示时根本发现不了"""
    h = _token(client, "李小明")
    r = client.post("/api/tasks", json={"title": "交材料", "due_at": "2026-13-40"}, headers=h)
    assert r.status_code == 400
    assert "格式" in r.json()["detail"]


def test_改待办时间格式非法返回400(client):
    h = _token(client, "李小明")
    tid = client.post("/api/tasks", json={"title": "交材料"}, headers=h).json()["id"]
    r = client.put(f"/api/tasks/{tid}", json={"title": "交材料", "due_at": "下周三"}, headers=h)
    assert r.status_code == 400


def test_建待办时合法时间原样保留(client):
    h = _token(client, "李小明")
    client.post("/api/tasks", json={"title": "交材料", "due_at": "2026-11-09T20:30"}, headers=h)
    tasks = client.get("/api/tasks", headers=h).json()
    assert tasks[0]["due_at"] == "2026-11-09T20:30"


def test_纠错时只写日期补到当天最后一分钟(client):
    """纯日期按 23:59 算，与解析提示词里的默认口径一致（db._norm_field 归一化）"""
    h = _token(client, "李小明")
    nid = _parse(client, h)["notice_id"]
    r = client.put(f"/api/notices/{nid}/fields", json={"fields": {"deadline": "2026-11-09"}}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["notice"]["deadline"] == "2026-11-09T23:59"


def test_纠错时间认不出来返回400(client):
    h = _token(client, "李小明")
    nid = _parse(client, h)["notice_id"]
    r = client.put(f"/api/notices/{nid}/fields", json={"fields": {"deadline": "十一月九日"}}, headers=h)
    assert r.status_code == 400


# ---------------- 鉴权分支：401 / 403 / 404 各一条 ----------------
def test_未登录访问受保护接口返回401(client):
    assert client.get("/api/tasks").status_code == 401
    assert client.get("/api/notices").status_code == 401
    assert client.post("/api/parse", json={"text": NOTICE_TEXT}).status_code == 401


def test_带上别人的user_id返回403(client):
    """故意不做“悄悄忽略 user_id”：改了数字要立刻被挡回来，调试时一眼看出谁在越权"""
    _token(client, "李小明")
    me = client.post("/api/login", json={"name": "李小明"}).json()
    other = _token(client, "王小红")
    r = client.get(f"/api/tasks?user_id={me['id']}", headers=other)
    assert r.status_code == 403
    assert "别人" in r.json()["detail"]


def test_操作别人的待办返回404(client):
    """不泄露“这条存在”：「别人的待办」与「不存在的待办」返回同一个码，
    否则 403 就成了“这个 id 真实存在”的探测器。"""
    h1 = _token(client, "李小明")
    h2 = _token(client, "王小红")
    tid = client.post("/api/tasks", json={"title": "交材料"}, headers=h1).json()["id"]
    assert client.post(f"/api/tasks/{tid}/done", headers=h2).status_code == 404
    assert client.delete(f"/api/tasks/{tid}", headers=h2).status_code == 404
    # 本人仍然能操作，确认不是“谁都动不了”
    assert client.post(f"/api/tasks/{tid}/done", headers=h1).status_code == 200


def test_同学不能看纠错汇总(client):
    """纠错汇总带班委视角（谁的样本、纠正率），同学一律 403"""
    h = _token(client, "李小明", role="student")
    r = client.get("/api/corrections/summary", headers=h)
    assert r.status_code == 403


# ---------------- 正常链路：字段装配与“没改就不算纠错” ----------------
def test_解析返回五个字段行且都带出处(client):
    h = _token(client, "李小明")
    d = _parse(client, h)
    assert d["notice_id"] > 0
    assert [f["key"] for f in d["fields"]] == ["title", "deadline", "location", "materials", "action"]
    assert d["overall_confidence"] >= 0.8
    assert all(f["evidence"] for f in d["fields"]), "五条出处都该在原文里核到"


def test_纠错没改任何值时不算一次纠错(client):
    """点开看一眼再保存不该进纠错样本，否则纠正率那个指标会被“确认动作”稀释掉"""
    h = _token(client, "李小明")
    d = _parse(client, h)
    same = {f["key"]: f["value"] for f in d["fields"]}
    r = client.put(f"/api/notices/{d['notice_id']}/fields", json={"fields": same}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == []


def test_建待办只给日期时按当天最后一分钟算(client):
    """只写日期就存成 00:00 的话，提醒会在截止那天的零点弹出，
    而用户的意思是"这天结束前"。#11 登记的缺陷，前端 normalizeDue 一直兜着，
    但这个约定不能只靠前端的自觉"""
    h = _token(client, "李小明")
    client.post("/api/tasks", json={"title": "交材料", "due_at": "2026-11-09"}, headers=h)
    tasks = client.get("/api/tasks", headers=h).json()
    assert tasks[0]["due_at"] == "2026-11-09T23:59"


def test_卡片和待办对同一个日期的归一化一致(client):
    """同一个「2026-11-09」在纠错接口和待办接口必须落成同一个时刻。

    以前两处各写了一套归一化：卡片补 23:59、待办补 00:00。
    同一条通知在卡片和待办里显示不同的截止时间，演示时几乎不可能发现。
    """
    h = _token(client, "李小明")
    nid = _parse(client, h)["notice_id"]
    client.put(f"/api/notices/{nid}/fields", json={"fields": {"deadline": "2026-11-09"}}, headers=h)
    card_due = next(n for n in client.get("/api/notices", headers=h).json() if n["id"] == nid)["deadline"]
    client.post("/api/tasks", json={"title": "交材料", "due_at": "2026-11-09"}, headers=h)
    task_due = client.get("/api/tasks", headers=h).json()[0]["due_at"]
    assert card_due == task_due == "2026-11-09T23:59"


def test_日期形状对但日子不存在时给中文报错(client):
    """2026-13-40 能过正则、过不了 strptime，透出来是英文的 "does not match format"，
    用户看不懂；必须换成一句人话"""
    h = _token(client, "李小明")
    r = client.post("/api/tasks", json={"title": "交材料", "due_at": "2026-13-40"}, headers=h)
    assert r.status_code == 400
    assert "格式" in r.json()["detail"]
