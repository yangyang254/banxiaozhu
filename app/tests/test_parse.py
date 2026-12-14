"""parse_notice 的出处校验回归用例（对应 12-08 的 P0-1 修复）

跑法（在 app 目录下）：
    python -m pytest tests/test_parse.py -v

这里不打真实网络：monkeypatch 掉 llm.chat，直接把“模型会返回的 JSON”喂进去，
所以离线、无 Key 也能跑，CI 里也稳。
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm  # noqa: E402

# 2026-10-28 是星期三；“下周三”= 2026-11-04，正好能和原文里的“11月4日”对上
TODAY = "2026-10-28"
WEEKDAY = "三"

TEXT = "【教务通知】请于11月4日前把学生证复印件交到实验楼A302办公室，逾期不再受理。"


def _run(monkeypatch, payload, text=TEXT):
    """把 payload 当成模型返回值，跑一遍 parse_notice"""
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: json.dumps(payload, ensure_ascii=False))
    return llm.parse_notice(text, TODAY, WEEKDAY)


def _payload(**override):
    base = {
        "title": "补办学生证",
        "deadline": "2026-11-04T23:59",
        "location": "实验楼A302",
        "materials": ["学生证复印件"],
        "action": "11月4日前把学生证复印件交到实验楼A302办公室",
        "confidence": {"title": 0.9, "deadline": 0.92, "location": 0.95,
                       "materials": 0.8, "action": 0.85},
        "evidence": {
            "title": "学生证",
            "deadline": "11月4日前",
            "location": "实验楼A302办公室",
            "materials": "学生证复印件",
            "action": "11月4日前把学生证复印件交到实验楼A302办公室",
        },
    }
    for k, v in override.items():
        if k in ("evidence", "confidence"):
            base[k].update(v)
        else:
            base[k] = v
    return base


def test_逐字命中时字段与置信度都保留(monkeypatch):
    r = _run(monkeypatch, _payload())
    assert r["fields"]["deadline"] == "2026-11-04T23:59"
    assert r["fields"]["location"] == "实验楼A302"
    assert r["confidence"]["deadline"] == 0.92
    assert r["evidence"]["deadline"] == "11月4日前"
    assert r["unverified"] == []


def test_编造出处时事实字段被真丢弃(monkeypatch):
    """这是修复前最危险的情形：出处是编的，字段却挂着 95% 的“可信”"""
    p = _payload(evidence={"location": "实验楼B区302", "deadline": "12月31日前"})
    r = _run(monkeypatch, p)

    assert r["fields"]["location"] is None
    assert r["fields"]["deadline"] is None
    assert r["confidence"]["location"] == 0.0
    assert r["confidence"]["deadline"] == 0.0
    assert r["evidence"]["location"] is None
    assert set(r["unverified"]) >= {"location", "deadline"}


def test_同义改写不被误杀(monkeypatch):
    """模型把“下周三前”规范成“11月4日前”，原文只写了“下周三前”，字段应保留"""
    text = "【教务通知】请于下周三前把学生证复印件交到实验楼A302办公室。"
    p = _payload(evidence={"deadline": "11月4日前"})
    p["deadline"] = "2026-11-04T23:59"
    r = _run(monkeypatch, p, text=text)

    assert r["fields"]["deadline"] == "2026-11-04T23:59"
    assert r["confidence"]["deadline"] == 0.92
    assert r["evidence"]["deadline"] == "11月4日前"


def test_标点与空白差异算命中(monkeypatch):
    p = _payload(evidence={"location": "实验楼 A302 办公室"})
    r = _run(monkeypatch, p)
    assert r["fields"]["location"] == "实验楼A302"
    assert r["evidence"]["location"] == "实验楼 A302 办公室"


def test_摘要字段核不到出处时保留文字但降级为待确认(monkeypatch):
    """标题是归纳出来的，清空会让卡片没法认；这里只把置信度打到 0，强制用户确认"""
    p = _payload(evidence={"title": "通知第一段第 3 行", "action": "见附件流程说明"})
    r = _run(monkeypatch, p)

    assert r["fields"]["title"] == "补办学生证"
    assert r["confidence"]["title"] == 0.0
    assert r["fields"]["action"] is not None
    assert r["confidence"]["action"] == 0.0
    assert {"title", "action"} <= set(r["unverified"])


def test_模型返回脏数据时走兜底且不误清字段(monkeypatch):
    """兜底路径没有逐字出处，不能套用丢弃规则，否则断网时卡片会全空"""
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: "抱歉，我无法输出 JSON")
    r = llm.parse_notice(TEXT, TODAY, WEEKDAY)

    assert "规则兜底" in r["model"]
    assert r["fields"]["deadline"] is not None
    assert r["unverified"] == []


# ---------------- 归一化的三条等价规则（12-14 补充） ----------------
# 这三条覆盖 _dates_in 里三个不同的换算分支，而不是同一分支换个说法：
# 中文数字、跨年修正、周几换算。


def test_中文数字日期与阿拉伯数字等价(monkeypatch):
    """原文写「十一月四日」，模型给「11月4日前」——指的是同一天，不该被当成编造"""
    text = "【教务通知】请于十一月四日前把学生证复印件交到实验楼A302办公室。"
    p = _payload(evidence={"deadline": "11月4日前"})
    r = _run(monkeypatch, p, text=text)

    assert r["fields"]["deadline"] == "2026-11-04T23:59"
    assert r["confidence"]["deadline"] == 0.92


def test_年底写的月份指明年(monkeypatch):
    """12 月底的通知里写「1月5日」，指的是明年 1 月 5 日。
    不修这一步的话，跨年的通知会被判成“出处编造”，字段直接清空。"""
    text = "【教务通知】请于1月5日前把学生证复印件交到实验楼A302办公室。"
    p = _payload(evidence={"deadline": "2027年1月5日前"}, deadline="2027-01-05T23:59")
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: json.dumps(p, ensure_ascii=False))
    r = llm.parse_notice(text, "2026-12-30", "三")

    assert r["fields"]["deadline"] == "2027-01-05T23:59"
    assert r["confidence"]["deadline"] == 0.92


def test_本周几与具体日期等价(monkeypatch):
    """「本周五」和「10月30日」是同一天（2026-10-28 是周三）"""
    text = "【教务通知】请于本周五前把学生证复印件交到实验楼A302办公室。"
    p = _payload(evidence={"deadline": "10月30日前"}, deadline="2026-10-30T23:59")
    r = _run(monkeypatch, p, text=text)

    assert r["fields"]["deadline"] == "2026-10-30T23:59"
    assert r["confidence"]["deadline"] == 0.92
