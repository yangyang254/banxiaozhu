"""llm 的纯函数用例：模型返回文本的解析、模型不可用时的规则兜底

跑法（在 app 目录下）：
    python -m pytest tests/test_llm.py -v

这两组都不碰网络，所以离线、无 Key 也能跑。
_fallback_extract 尤其值得测死：它决定“模型挂了还能不能把流程走完”，
而这条路径一年也用不上一次，只靠人脑记着是不行的。

关于 xfail：标了 strict=True 的用例记录的是**已知缺陷**（期望的正确行为 vs 现状）。
它们现在不会让 CI 红，但修好之后会变成 xpass 并报错，提醒把标记摘掉——
这样缺陷有登记、又不至于把错误行为固化成"约定"。
现有 3 处（地点「交到」、材料吞动词、待办不补 23:59）已在 #14 冻结日修完并摘掉标记。
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm  # noqa: E402

NOTICE = "【教务通知】请于11月4日18:00前，把学生证复印件、一寸照片交到实验楼A302办公室，逾期不候。"


# ---------------- _loads_json：模型返回的文本 → dict ----------------
@pytest.mark.parametrize(
    "raw",
    [
        '{"title": "交学生证"}',                                  # 干净的 JSON
        '```json\n{"title": "交学生证"}\n```',                    # 代码块包裹（模型很爱这么回）
        '好的，解析结果如下：\n{"title": "交学生证"}\n还需要补充吗？',   # 前后夹着闲聊
    ],
)
def test_能从各种包裹里取出_json(raw):
    assert llm._loads_json(raw) == {"title": "交学生证"}


def test_合法但不是对象时返回_none():
    """数组也是合法 JSON，但调用方要的是 dict；这里必须给 None，让它走兜底"""
    assert llm._loads_json('[{"title": "x"}]') is None


@pytest.mark.parametrize("raw", ["", "   ", None, "抱歉，我无法输出 JSON"])
def test_空内容与纯聊天返回_none(raw):
    assert llm._loads_json(raw) is None


def test_大括号里不是合法_json_也返回_none():
    """走到“截取第一个 { 到最后一个 }”这条退路，二次解析仍失败，不能抛异常"""
    assert llm._loads_json("{不是json}") is None


# ---------------- _fallback_extract：断网时的规则兜底 ----------------
def test_兜底抽出日期():
    f = llm._fallback_extract(NOTICE)
    assert f["deadline"] is not None, "这段原文里有「11月4日」，兜底不该抽不到"
    # 只断言月日：年份取自正文，用例不该把它固定成某一年（#14 要改掉硬编码 2026）
    assert f["deadline"][5:10] == "11-04"


def test_兜底抽出具体时刻():
    f = llm._fallback_extract(NOTICE)
    assert f["deadline"] is not None
    assert f["deadline"][11:] == "18:00"


def test_兜底优先采用正文里写明的年份():
    f = llm._fallback_extract("请于2027年3月9日前到图书馆交四级成绩单原件。")
    assert f["deadline"].startswith("2027-03-09")
    assert f["deadline"].endswith("23:59")  # 只给日期没给时间，默认当天最后一分钟


def test_兜底抽出材料且不重复():
    f = llm._fallback_extract(NOTICE)
    assert any("学生证复印件" in m for m in f["materials"])
    assert any("照片" in m for m in f["materials"])
    assert len(f["materials"]) == len(set(f["materials"]))
    # 「四级成绩单原件」会同时命中「成绩单」和「原件」两个后缀，
    # 只留更长的那个，否则卡片上会出现两条互相包含的重复项
    g = llm._fallback_extract("请交四级成绩单原件。")
    assert g["materials"] == ["四级成绩单原件"]


def test_兜底不提供逐字出处():
    """兜底是正则抽的，给不出原文片段；parse_notice 正是靠这一点决定不套用丢弃规则"""
    f = llm._fallback_extract(NOTICE)
    assert set(f["evidence"].values()) == {None}


def test_兜底能抽出交到后面的地点():
    """真实通知里最常见的写法是「交到实验楼A302办公室」，而「交到」从来不在
    「在 / 于 / 地点」这三个标志词里——这是 #11 登记、#14 修掉的缺陷"""
    f = llm._fallback_extract(NOTICE)
    assert f["location"] == "实验楼A302办公室"


def test_兜底抽取地点时不吃掉前面的日期():
    """「于2027年3月9日前到图书馆一楼大厅」曾把日期一起吞进地点，
    因为原来的字符类里收了数字。地点主体只收中文，日期就吃不进去了"""
    f = llm._fallback_extract("请于2027年3月9日前到图书馆一楼大厅交四级成绩单原件。")
    assert f["location"] == "图书馆一楼大厅"


def test_兜底的材料项是干净名词():
    f = llm._fallback_extract(NOTICE)
    assert f["materials"] == ["学生证复印件", "一寸照片"]


def test_兜底剥掉材料名前面的动词():
    """「把学生证复印件」曾把「把」也算进材料名，卡片上第一项显示成「把」"""
    f = llm._fallback_extract("请携带身份证复印件、两张一寸照片到实验楼A302。")
    assert f["materials"] == ["身份证复印件", "一寸照片"]
    assert all(not m.startswith(("把", "将", "交", "带")) for m in f["materials"])
