"""
llm.py —— 调 DeepSeek 接口的唯一出口

为什么单独一个文件？
  1. 换模型（豆包、Kimi、通义）只改这里，别的代码不动；
  2. 出问题只有一处要查；
  3. 提示词在 prompts.py，本文件只管“怎么发请求、怎么解析返回值”。
"""
import base64
import json
import os
import re
from datetime import date, datetime, timedelta

import httpx

import prompts

# key 从环境变量读，绝不写死在代码里（写死会被提交到 git 里泄露）
API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
# deepseek-chat 已于 2026-07-24 从官方模型列表下线；deepseek-flash 是现在的默认模型，
# 并且原生支持图片输入，所以识图和解析可以共用一个模型。
MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")

TIMEOUT = 60  # 秒。模型有时慢，给足时间


class LLMError(Exception):
    """模型调用失败时抛这个，前端会显示友好提示"""


def chat(messages, json_mode=False, temperature=0.2) -> str:
    """最底层：发一次对话请求，返回模型说的话（字符串）"""
    if not API_KEY:
        raise LLMError("没配置 DEEPSEEK_API_KEY，请在 app/.env 里填上你的 key")

    body = {
        "model": MODEL,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if json_mode:
        # 让模型只能输出 JSON，省掉一堆脏数据清洗逻辑
        body["response_format"] = {"type": "json_object"}

    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            r = client.post(
                f"{BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
    except httpx.HTTPError as e:
        raise LLMError(f"网络请求失败：{e}") from e

    if r.status_code != 200:
        raise LLMError(f"接口返回 {r.status_code}：{r.text[:200]}")

    data = r.json()
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as e:
        raise LLMError(f"接口返回格式异常：{str(data)[:200]}") from e


# ============ 截图识文（多模态）============
# 单独一组配置，是为了「识图模型」和「解析模型」可以不是同一个：
#   · 现在 DeepSeek 的 deepseek-flash 本身就能看图，所以默认全跟主配置走；
#   · 哪天要换通义 VL / GLM-4V，只改 .env 里的这三行，代码一行不动。
# 只配 DEEPSEEK_API_KEY 也能用：下面三项都是“没填就退回主配置”。
VISION_MODEL = os.getenv("DEEPSEEK_VISION_MODEL", "") or MODEL
VISION_BASE_URL = (os.getenv("DEEPSEEK_VISION_BASE_URL", "") or BASE_URL).rstrip("/")
VISION_API_KEY = os.getenv("DEEPSEEK_VISION_API_KEY", "") or API_KEY
VISION_TIMEOUT = 60  # 识图比纯文本慢，单独给一个超时（超时就降级，不拖死前端）

# 支持的图片格式：与 DeepSeek 视觉接口一致（JPEG / PNG / GIF / WebP）。
# 注意是**按文件内容判断**，不看文件名、也不信浏览器报的 Content-Type——
# 用户把 .png 改名成 .jpg 是很常见的事，信声明就会构造出一个模型认不出的 data URL。
_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def sniff_image_mime(data: bytes) -> str | None:
    """从文件头认出图片类型。认不出返回 None

    额外认出 HEIC（iPhone 相册默认格式）：它不是“认不出”，
    而是“认得出但模型不收”，调用方可以因此给出一句更有用的提示。
    """
    if not data or len(data) < 12:
        return None
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"heim", b"heis", b"mif1"):
        return "image/heic"
    return None


def image_to_text(image: bytes, mime: str) -> str:
    """截图 → 纯文本。失败抛 LLMError，由接口层决定怎么降级

    为什么返回“文字”而不是“字段”：
      字段要过出处校验，而校验的基准就是原文。先落一层文字，
      识图和手打就变成同一条路，模型看错字也能被后面的校验挡住。
    """
    if not VISION_API_KEY:
        raise LLMError("没配置视觉模型的 Key（DEEPSEEK_API_KEY 或 DEEPSEEK_VISION_API_KEY）")

    b64 = base64.b64encode(image).decode("ascii")
    body = {
        "model": VISION_MODEL,
        "messages": [
            {"role": "system", "content": prompts.OCR_SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompts.build_ocr_user()},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{mime};base64,{b64}",
                            # 截图里的字本来就小，缩到 512 会糊成一片，必须用原图
                            "detail": "high",
                        },
                    },
                ],
            },
        ],
        "temperature": 0,  # 转写要稳定，不要“发挥”
        "stream": False,
    }

    try:
        with httpx.Client(timeout=httpx.Timeout(VISION_TIMEOUT, connect=10)) as client:
            r = client.post(
                f"{VISION_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {VISION_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=body,
            )
    except httpx.TimeoutException as e:
        raise LLMError(f"识图超时（{VISION_TIMEOUT} 秒）") from e
    except httpx.HTTPError as e:
        raise LLMError(f"识图网络请求失败：{e}") from e

    if r.status_code != 200:
        # 400 最常见的原因是“这个模型不收图片”。把它翻译成人能看懂的话，
        # 否则演示时台上只会看到一串 JSON。
        snippet = r.text[:200]
        if r.status_code == 400 and ("image" in snippet.lower() or "modal" in snippet.lower()):
            raise LLMError(f"当前模型（{VISION_MODEL}）不支持图片输入，请改用 deepseek-flash")
        raise LLMError(f"识图接口返回 {r.status_code}：{snippet}")

    data = r.json()
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as e:
        raise LLMError(f"识图接口返回格式异常：{str(data)[:200]}") from e
    return (content or "").strip()


# ============ 通知解析 ============

FIELDS = ["title", "deadline", "location", "materials", "action"]

# 事实型字段：原文里能逐字核对的东西（日期、地点、材料）。
# 出处核不到就必须丢掉，否则等于让用户相信一个编造的数字。
STRICT_FIELDS = ("deadline", "location", "materials")
# 摘要型字段：本来就是模型归纳出来的句子（标题、待办动作），不强求逐字出现；
# 但出处核不到时置信度归 0，界面上会自动变成“待确认”。
SUMMARY_FIELDS = ("title", "action")

_PUNCT = set("，,。.、；;：:！!？?“”\"'‘’（）()【】[]《》〈〉…—－—_/\\|·~～　")
_CJK_NUM = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEK_IDX = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _norm(s: str) -> str:
    """去掉空白与标点、统一小写：判断“写法不同但指的是同一句话”"""
    if not s:
        return ""
    return "".join(ch.lower() for ch in s if not ch.isspace() and ch not in _PUNCT)


def _cjk_int(s: str) -> int:
    """阿拉伯数字或中文数字 → int，认不出来返回 -1"""
    if s.isdigit():
        return int(s)
    if s in _CJK_NUM:
        return _CJK_NUM[s]
    if len(s) == 2 and s[0] == "十":          # 十一 ~ 十九
        return 10 + _CJK_NUM.get(s[1], 0)
    if len(s) == 2 and s[1] == "十":          # 二十 / 三十
        return _CJK_NUM.get(s[0], 0) * 10
    if len(s) == 3 and s[1] == "十":          # 二十五
        return _CJK_NUM.get(s[0], 0) * 10 + _CJK_NUM.get(s[2], 0)
    return -1


def _dates_in(s: str, ref: date) -> set:
    """认出这段文字里所有的日期，返回 {'YYYY-MM-DD'}

    支持：2026-11-04 / 2026年11月4日 / 11月4日 / 十一月四日
          今天 / 明天 / 后天 / 大后天 / 本周三 / 下周三 / 下下周一
    目的只有一个：让“下周三”和“11月4日”能对上，而不是当成两个不同的东西。
    """
    s = s or ""
    out = set()
    num = r"\d{1,2}|[一二三四五六七八九十]{1,3}"
    for y, m, d in re.findall(rf"(?:(20\d{{2}})\s*[-/年]\s*)?({num})\s*[-/月]\s*({num})\s*[日号]?", s):
        mi, di = _cjk_int(m), _cjk_int(d)
        if mi < 1 or mi > 12 or di < 1 or di > 31:
            continue
        year = int(y) if y else ref.year
        try:
            got = date(year, mi, di)
        except ValueError:
            continue
        if not y and got < ref - timedelta(days=180):   # “1月5日”出现在年底 → 指明年
            try:
                got = date(year + 1, mi, di)
            except ValueError:
                continue
        out.add(got.isoformat())

    for word, delta in (("今天", 0), ("明天", 1), ("后天", 2), ("大后天", 3)):
        if word in s:
            out.add((ref + timedelta(days=delta)).isoformat())

    for m in re.finditer(r"(下下|下|本|这)?\s*(?:周|星期|礼拜)\s*([一二三四五六日天])", s):
        prefix = m.group(1) or "本"
        shift = {"本": 0, "这": 0, "下": 7, "下下": 14}[prefix]
        monday = ref - timedelta(days=ref.weekday())
        out.add((monday + timedelta(days=shift + _WEEK_IDX[m.group(2)])).isoformat())
    return out


def _evidence_ok(ev: str, field: str, value, raw_text: str, ref: date) -> bool:
    """这条出处能不能被原文核实

    四条通道，命中任意一条就算核实：
      1. 逐字出现在原文里（最严，也是文档原始规则）
      2. 忽略标点与空白后出现在原文里（“实验楼 A302”≈“实验楼A302”）
      3. 地点：允许“实验楼A302”与“实验楼A302办公室”这种包含关系
      4. 日期：语义等价即可（“下周三前”≈“11月4日前”）
    """
    ev = (ev or "").strip()
    if not ev:
        return False
    if ev in raw_text:
        return True

    n_ev, n_raw = _norm(ev), _norm(raw_text)
    if not n_ev:
        return False
    if n_ev in n_raw:
        return True

    n_val = _norm(value if isinstance(value, str) else "")
    if field == "location" and n_val and (n_val in n_ev or n_ev in n_val):
        if n_val in n_raw or n_ev in n_raw:
            return True

    if field == "deadline" or re.search(r"[日号月周]", ev):
        if _dates_in(ev, ref) & _dates_in(raw_text, ref):
            return True
    return False


def _ref_date(today: str) -> date:
    """把接口传进来的 today 字符串变成日期；取不到就用本机日期"""
    try:
        return datetime.strptime((today or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return date.today()


def parse_notice(text: str, today: str, weekday: str) -> dict:
    """把通知原文变成结构化字段。返回 {'fields':..., 'confidence':..., 'evidence':..., 'model':...}"""
    raw = chat(
        [
            {"role": "system", "content": prompts.EXTRACT_SYSTEM},
            {"role": "user", "content": prompts.build_extract_user(text, today, weekday)},
        ],
        json_mode=True,
        temperature=0.1,
    )
    data = _loads_json(raw)
    from_model = data is not None
    if not from_model:
        # 模型偶尔会不听话（返回带 ```json 的文本），先抢救一次，还不行就走规则兜底
        data = _fallback_extract(text)
        used_model = MODEL + "（规则兜底）"
    else:
        used_model = MODEL

    fields = {k: data.get(k) for k in FIELDS}
    if not isinstance(fields.get("materials"), list):
        fields["materials"] = []

    conf = {}
    for k in FIELDS:
        v = (data.get("confidence") or {}).get(k)
        try:
            conf[k] = round(float(v), 2)
        except (TypeError, ValueError):
            conf[k] = 0.0

    evidence = {k: None for k in FIELDS}
    unverified = []
    if from_model:
        # 出处校验：原文里核不到的字段，不许再挂着 0.9 的“可信”
        ref = _ref_date(today)
        raw_ev = data.get("evidence") or {}
        for k in FIELDS:
            ev = raw_ev.get(k)
            if isinstance(ev, str) and _evidence_ok(ev, k, fields.get(k), text, ref):
                evidence[k] = ev.strip()
                continue
            evidence[k] = None
            if not fields.get(k):
                continue                      # 本来就没抽到，不用处理
            unverified.append(k)
            if k in STRICT_FIELDS:
                # 事实型字段：真丢弃，宁可让用户手填，也不给一个假数
                fields[k] = [] if k == "materials" else None
            conf[k] = 0.0                     # 摘要型字段保留文字，但降级为“待确认”
    else:
        # 规则兜底本来就给不出逐字出处，置信度 0.4 已低于阈值，交给用户确认
        diff = data.get("evidence") or {}
        evidence = {k: diff.get(k) for k in FIELDS}

    return {"fields": fields, "confidence": conf, "evidence": evidence,
            "model": used_model, "unverified": unverified}


def _loads_json(raw: str):
    """模型返回的文本 → dict。失败返回 None"""
    raw = (raw or "").strip()
    # 去掉可能出现的 ```json ... ``` 包裹
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        # 退一步：从文本里截取第一个 { 到最后一个 }
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(raw[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
        return None


# ---------------- 兜底用的正则（放在函数外面，编译一次，也让规则一眼能看全）----------------

# 地点：先找"地点标志词"，再往后收一个"带地点尾字"的短语。
# 只认「在 / 于 / 地点」是不够的——真实通知里最常见的写法是「交到实验楼A302办公室」，
# 「交到」从来不在那三个字里，于是地点整条抽不出来（#11 登记的缺陷）。
_LOC_CUE = r"(?:地点|地点是|(?:交|送|放|递|发|报|提交)(?:到|至|回)?|到|在|于)"
_LOC_RE = re.compile(
    _LOC_CUE
    + r"\s*(?:[:：]|在|于|是)?\s*"      # 「地点在行政楼301」这种写法
    # 主体收中文，不收数字：否则「于2027年3月9日前到图书馆」会把日期一起吞进地点。
    # 下限是 0 而不是 2：「在操场集合」里的「操场」本身就是地点尾字，前面没有修饰
    + r"([\u4e00-\u9fa5]{0,12}(?:楼|馆|厅|室|中心|操场|食堂|礼堂|校区|广场)"
    + r"[0-9A-Za-z]*"                    # 门牌号：A302
    + r"(?:办公室|会议室|教室|大厅|门口)?)"   # 可选的房间后缀
)

# 材料：以「复印件 / 原件 / …」结尾的短语。
# 旧写法用贪婪的 {2,10} 从前往后吃，结果「把学生证复印件」连动词一起算进材料名，
# 材料清单第一项显示成「把」——台上投影出来就是"这程序怎么把动词当材料"。
# 现在改成从后缀往前回退：带着动词和地点一起往后吃的路被堵死了。
_MAT_SUFFIX_RE = re.compile(
    r"复印件|原件|照片|证明|申请书|成绩单|报名表|登记表|申请表|审批表"
    r"|档案|学生证|身份证|团员证|户口本"
)

# 回退时遇到这些字就停：动词 / 助词 / 介词。它们粘在名词前面，带走只会让材料名变成半截话。
# 注意别把「份」「位」这类字放进来 —— 它们是名词的一部分（身**份**证、单**位**证明），
# 当分隔符会把材料名截断成「证复印件」。真正要挡的是"两张"的「张」这种。
_MAT_STOP = set("把将交送带需请各并于从前向对至到在给的和与及也就都要上下来去往每如若另须必张两几好领取")

# 再保险一层：如果停字表漏了某个动词，至少把开头那一个字剥掉
_MAT_VERBS = (
    "携带", "带上", "带好", "提交", "上交", "交到", "送到", "准备", "备好", "复印", "打印",
    "把", "将", "带", "交", "送", "需", "要", "请", "各", "并", "和", "与", "及", "的",
)


def _clean_material(name: str) -> str:
    """剥掉材料名前面粘上的动词（「把学生证复印件」→「学生证复印件」）

    只剥一层、且剥完至少还剩 2 个字：宁可留个带动词的脏名字，也不能把
    「复印件」剥成「件」——兜底结果本来就会标成待确认，脏但可读好过残缺。
    """
    for v in _MAT_VERBS:
        if name.startswith(v) and len(name) - len(v) >= 2:
            return name[len(v):]
    return name


def _materials_in(text: str) -> list:
    """从原文里收回材料清单：先定位后缀，再往前收最多 6 个汉字"""
    out = []
    for m in _MAT_SUFFIX_RE.finditer(text):
        start = m.start()
        while start > 0 and m.start() - start < 6:
            ch = text[start - 1]
            if ch in _MAT_STOP or not ("\u4e00" <= ch <= "\u9fa5"):
                break            # 撞到动词/标点/数字就停，不再往前吃
            start -= 1
        name = _clean_material(text[start:m.start()] + m.group(0))
        if name and name not in out:
            out.append(name)
    # 「四级成绩单原件」会同时命中「成绩单」和「原件」两个后缀，生成两条互相包含的结果，
    # 只留更长的那条（短的已经在长的里面，展示出来像重复项）
    out = [n for n in out if not any(n != o and n in o for o in out)]
    return out[:6]


def _fallback_extract(text: str, ref: date | None = None) -> dict:
    """接口挂了/返回脏数据时的兜底：纯正则，保证功能不中断（准确率不如模型，但不会白屏）

    这段代码的价值在于：演示当天网断了，你还能把流程走完。
    所以它的目标不是"抽得准"，而是"抽得出、且抽错也看得出来"——置信度一律 0.4，
    低于阈值，界面上都会标成待确认。

    ref：把哪天算作"今天"。默认取真实今天；评测集用它把"本周五"这类写法钉死，
    否则同一份评测集隔一天跑出不同结果。
    """
    ref = ref or datetime.now().date()
    deadline = None
    m = re.search(r"(\d{1,2})\s*[月月]\s*(\d{1,2})\s*[日号]", text)
    if m:
        mi, di = int(m.group(1)), int(m.group(2))
        if 1 <= mi <= 12 and 1 <= di <= 31:
            y = re.search(r"(20\d{2})", text)
            if y:
                year = y.group(1)
            else:
                # 年份不自己推算，交给 _dates_in —— 和出处校验用的是同一套规则。
                # 「1月5日」写在 12 月的通知里指的是明年，这条判断只能有一份实现；
                # 以前兜底硬编码 2026，过一年所有兜底结果都变成"去年的日期"。
                cands = [d for d in sorted(_dates_in(text, ref)) if d.endswith(f"-{mi:02d}-{di:02d}")]
                year = cands[0][:4] if cands else str(ref.year)
            deadline = f"{year}-{mi:02d}-{di:02d}T23:59"
            # 时刻只在"日期之后、同一个分句之内"找。全文找的话，
            # 「11月20日起，每天7:00-8:00晨跑」会把 07:00 当成截止时刻。
            tail = re.split(r"[，,。；;！!？?\n]", text[m.end():])[0]
            hm = re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})", tail)
            if hm:
                deadline = deadline[:10] + f"T{int(hm.group(1)):02d}:{hm.group(2)}"
    else:
        # 没有「X月X日」也可能是「本周五」「明天」，同样交给 _dates_in
        found = sorted(_dates_in(text, ref))
        if found:
            deadline = found[0] + "T23:59"
            # 「本周五17:00集合」这种，时刻挂在那个词后面
            tok = re.search(
                r"(?:今天|明天|后天|大后天|(?:下下|下|本|这)?\s*(?:周|星期|礼拜)\s*[一二三四五六日天])", text
            )
            if tok:
                tail = re.split(r"[，,。；;！!？?\n]", text[tok.end():])[0]
                hm = re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})", tail)
                if hm:
                    deadline = deadline[:10] + f"T{int(hm.group(1)):02d}:{hm.group(2)}"

    loc = None
    ml = _LOC_RE.search(text)
    if ml:
        loc = ml.group(1)

    materials = _materials_in(text)

    first = re.split(r"[。！\n]", text.strip())[0]
    return {
        "title": (first[:14] or "未命名通知"),
        "deadline": deadline,
        "location": loc,
        "materials": materials[:6],
        "action": first[:60],
        "confidence": {"title": 0.5, "deadline": 0.4 if deadline else 0, "location": 0.4 if loc else 0,
                       "materials": 0.4 if materials else 0, "action": 0.4},
        "evidence": {"title": None, "deadline": None, "location": None, "materials": None, "action": None},
    }


# ============ 班级问答 ============

def answer_question(question: str, kb_items) -> str:
    return chat(
        [
            {"role": "system", "content": prompts.ASK_SYSTEM},
            {"role": "user", "content": prompts.build_ask_user(question, kb_items)},
        ],
        json_mode=False,
        temperature=0.3,
    ).strip()
