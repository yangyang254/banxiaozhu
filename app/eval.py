"""eval.py —— 用评测集把解析准确率量出来，而不是"感觉还行"

用法（在 app 目录下）：
    python eval.py                # 走真实模型，30 条约 3 分钟，需要 .env 里的 Key
    python eval.py --rules-only   # 只跑规则兜底：不联网、不花钱，得到"模型全挂"时的下限
    python eval.py --limit 5      # 只跑前 5 条，调提示词时省时间

判定标准（写死在这里，避免每次口径漂移）：
    deadline   归一化到分钟精度后完全相等（标准答案为空时，模型也不许硬编一个）
               语义是"过了这个点就晚了"：区间类取末日（1月10日-1月12日的考试，
               到12日23:59才算关闭），没有终点的（每天7:00-8:00晨跑）留空。
    materials  双向对应即可：每一期望项都能在结果里找到、结果里也不许多出无关项。
               允许模型带上数量或所属前缀（「两张一寸照片」≈「一寸照片」），
               但不允许凭空多一项——多出来的材料会让同学白准备。
               语义是"要带在身上、交上去的东西"：「把X交给/交到/交至/交回Y」里的X算
               （登记表、申请书、节目单），哪怕它同时是这件事的主题词；
               「到Y领取X」里的X是领回来的，不算。线上填报、口头汇报、
               群里汇总发一下的，也不算。
    location   互相包含即算对（"图书馆" vs "图书馆一楼大厅" 只是粒度不同）
    title      标准答案里的关键词全部出现
「全对」= 四个字段都中。

三处边界标注（2026-12-17 逐条复查，改法方向相反，依据是同一条：按字段语义归位）：
    #14「将元旦晚会节目单交至学生会办公室」材料**补上**「节目单」。
        原先记空，理由是主题词就是节目单、不必重复。可 #6「四级报名表交到教务科」、
        #21「登记表交到团委」是同一个句式，那两条都记了——同句式两种标法，
        标准答案自己就矛盾了。这是加严：期望从0项变1项，模型漏抽就丢一分。
    #18「到学院办公室领取四六级成绩单」材料**改回空**。
        原先记了「四六级成绩单」，等于把领回来的东西算成要带去的。#2「携带身份证原件」、
        #30「带身份证复印件」那才是材料。这是放宽：模型给空是对的。
    #24「1月10日-1月12日进行期末考试」截止改记 1-12 23:59。
        原先记 1-10，把开考日当成"截止"，学生11日看到会以为已经过期，可考试还剩两天——
        那是有害的错误信息。deadline 是最后期限，区间取末日。模型给 1-12 算对，给空算漏。

两处材料改动方向相反，不是往分数上凑：改前4轮里 #14 漏1次、#18 稳定漏4次、#24 一次没中。

单次数字会抖，得连着报（别只贴运气好的那轮）：
    deepseek-flash 在边界样例上不稳定：#14 的材料、#24 的截止、#26 的 14:20/14:30，
    同一条重跑三次能出两种结果。30条里差一条就是3.3个百分点，
    所以指标按多轮给区间，不拿最好的一次当结论。

为什么不用"集合完全相等"判材料：
    第一轮就栽在这上面。「两张一寸照片」和「一寸照片」被严格相等判成错，
    但模型并没有理解错——那是口径问题，不是准确率问题。指标把两种错混在一起，
    数字就没有意义了。

为什么每条记录自带 ref_date：
    "本周五""1月5日"这类写法，正确答案取决于"今天是哪天"。把"今天"写进数据，
    换个日子重跑结果也不会变；否则这份评测集只能在自己写它那天用一次。

答辩口径提醒：这是**我们自己标的 30 条**，不是公开数据集。
说"在自建评测集上 X%"是诚实的，说"准确率 X%"会被追问样本怎么来的。
"""
import argparse
import csv
import os
import re
import sys
from datetime import datetime

import config

config.load_env()  # 模型模式要读 .env 里的 Key，必须在 import llm 之前

import llm  # noqa: E402

CSV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "评测集.csv")
WEEKDAY_CN = "一二三四五六日"


# ---------------------------------------------------------------- 归一化与判定
def _norm_dt(value):
    """"2026-11-04" / "2026-11-04T18:00" / 带秒的时间 → 统一成分钟精度，空值统一成空串"""
    s = ("" if value is None else str(value)).strip()
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s).replace(second=0, microsecond=0).isoformat(timespec="minutes")
    except ValueError:
        return s  # 认不出来就原样比，至少能看出差在哪


def _as_list(value):
    if isinstance(value, list):
        items = value
    else:
        items = re.split(r"[|、,，;；]", str(value or ""))
    return [x.strip() for x in items if str(x).strip()]


def _mat_ok(expect, got):
    """材料清单：双向对应，允许粒度与数量修饰，但不许凭空多一项"""
    e, g = _as_list(expect), _as_list(got)
    if not e and not g:
        return True

    def hit(a, b):
        return any(a in x or x in a for x in b)

    return all(hit(x, g) for x in e) and all(hit(x, e) for x in g)


def _loc_ok(expect, got):
    e, g = (expect or "").strip(), (got or "").strip()
    if not e:
        return not g          # 标准答案没有地点，模型也不该硬编一个
    if not g:
        return False
    return e in g or g in e   # 粒度不同不算错


def _title_ok(kw, got):
    keys = [k.strip() for k in re.split(r"[|、,，;；]", kw or "") if k.strip()]
    got = (got or "").strip()
    return bool(keys) and all(k in got for k in keys)


def _run_one(row, rules_only):
    """返回 (字段字典, 用的模型名)"""
    text = row["raw_text"]
    ref = datetime.strptime(row["ref_date"], "%Y-%m-%d")
    if rules_only:
        # 把评测集里的"今天"传进去，否则「本周五」会按真实日历算，结果不可复现
        return llm._fallback_extract(text, ref.date()), "规则兜底"
    res = llm.parse_notice(text, row["ref_date"], WEEKDAY_CN[ref.weekday()])
    return res["fields"], res["model"]


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules-only", action="store_true", help="只跑规则兜底，不调模型")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条")
    args = ap.parse_args()

    with open(CSV_PATH, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if args.limit:
        rows = rows[: args.limit]

    print("=" * 66)
    print(f"  评测集：{len(rows)} 条 · 模式：{'规则兜底（不联网）' if args.rules_only else '真实模型'}")
    print("=" * 66)

    hits = {"deadline": 0, "location": 0, "materials": 0, "title": 0}
    all_ok = 0
    failed_calls = 0
    used_models = set()
    misses = []

    for i, row in enumerate(rows, 1):
        try:
            fields, model = _run_one(row, args.rules_only)
        except llm.LLMError as e:
            failed_calls += 1
            misses.append((row["id"], "调用失败", str(e)[:60], ""))
            print(f"  [{row['id']:>2}] 调用失败：{e}")
            continue
        used_models.add(model)

        ok = {
            "deadline": _norm_dt(fields.get("deadline")) == _norm_dt(row["deadline"]),
            "location": _loc_ok(row["location"], fields.get("location")),
            "materials": _mat_ok(row["materials"], fields.get("materials")),
            "title": _title_ok(row["title_kw"], fields.get("title")),
        }
        for k, v in ok.items():
            hits[k] += int(v)
        if all(ok.values()):
            all_ok += 1

        # 只打印没全对的，全对的刷屏没意义
        if not all(ok.values()):
            bad = [k for k, v in ok.items() if not v]
            print(f"  [{row['id']:>2}] 未中：{'/'.join(bad)}")
            if "deadline" in bad:
                print(f"       截止 期望 {row['deadline'] or '(空)'}  实际 {fields.get('deadline') or '(空)'}")
            if "location" in bad:
                print(f"       地点 期望 {row['location'] or '(空)'}  实际 {fields.get('location') or '(空)'}")
            if "materials" in bad:
                print(f"       材料 期望 {_as_list(row['materials'])}  实际 {_as_list(fields.get('materials'))}")
            if "title" in bad:
                print(f"       事项 关键词 {row['title_kw']}  实际 {fields.get('title')}")

    n = len(rows)
    print()
    print("-" * 66)
    print(f"  {'字段':<10}{'命中':>8}{'命中率':>10}")
    for k, label in (("deadline", "截止时间"), ("location", "地点"),
                     ("materials", "所需材料"), ("title", "事项关键词")):
        print(f"  {label:<10}{hits[k]:>4}/{n:<4}{hits[k] / n * 100:>9.1f}%")
    print(f"  {'全对':<10}{all_ok:>4}/{n:<4}{all_ok / n * 100:>9.1f}%")
    print("-" * 66)
    if used_models:
        print(f"  模型：{'、'.join(sorted(used_models))}")
    if failed_calls:
        print(f"  调用失败：{failed_calls} 条（未计入命中，分母仍是 {n}）")
    print("  判定口径见文件开头；地点与材料允许粒度差异，截止时间严格相等。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
