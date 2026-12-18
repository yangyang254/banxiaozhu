# 班小助 BanXiaoZhu · 校园事务智能体

> 把班级群里刷屏的通知，变成今天该做的那几件事。

**团队**：智班工坊　｜　肖武阳（3124004185）、刘旭波（3124004175）、王梓瀚（3124004181）
**课程**：软件工程 · 计科 24 级 78 班（广东工业大学 计算机学院）
**当前版本**：`v1.0.0-beta` —— Beta 冲刺交付，**可直接运行**

---

## 一、这是什么

班小助把一条格式混乱的班级群通知（时间、地点、材料、要做什么混在一段话里）变成一张结构化卡片，
并据此生成待办、按时提醒；同学对班级事务有疑问时可以问它，它**只依据班委维护的班级资料作答，并给出依据条目**。

它解决的不是"信息太少"，而是**"信息太多、太碎、没人替你翻译成行动"**。

## 二、已交付的功能

| 功能 | 说明 | 状态 |
| --- | --- | --- |
| 通知解析 | 粘贴通知 → 事项 / 截止时间 / 地点 / 材料 / 要做的事 | ✅ Alpha |
| 字段级溯源 | 每个字段带原文出处与置信度，<0.75 标黄「待确认」 | ✅ Alpha |
| 待办清单 | 用户确认后才建待办，可编辑、可勾选完成 | ✅ Alpha |
| 三级提醒 | 提前 1 天 / 2 小时 / 10 分钟各一次，同档不重复 | ✅ Alpha |
| 有依据的问答 | 只依据班级资料作答，必须写「依据：第 N 条」 | ✅ Alpha |
| 截图 OCR 解析 | 选图 / Ctrl+V 粘贴 / 拖拽三种入口，识别后走同一条解析链路；HEIC 提示转 JPG，模型不可用时降级不建通知 | ✅ Beta |
| 字段纠错闭环 | 卡片上直接改字段，改完即生效并计入纠错样本 | ✅ Beta |
| 身份与权限 | 昵称 + 角色；班委写资料需邀请码（`BXZ_COMMITTEE_CODE`）；token 库里只存摘要、可撤销、带过期 | ✅ Beta |
| 解析质量度量 | 30 条自建评测集 + `eval.py`；deepseek-flash 三轮 95.6%，断网兜底 13.3% | ✅ Beta |

**仍未做（迭代 2 / 迭代 3，不在 Beta 这次冲刺范围内）**：课表导入与周视图（FR-09）、
课表冲突检测与周计划（FR-10）、事务办理引导（FR-11）、硬件班牌。

## 三、快速开始

### 方式 A：免安装版（推荐，给评审 / 助教）

1. 下载 Releases 中的 `班小助-免安装版.zip` 并解压（`.exe` 与 `_internal/` 必须同目录）
2. 把 `app/.env.example` 复制为同目录下的 `.env`，填入自己的 `DEEPSEEK_API_KEY`
3. 双击 `班小助.exe`，浏览器自动打开 `http://127.0.0.1:8000`
4. 右上角填昵称、选角色（同学 / 班委）→ 进入

> 首次运行会自动创建 `banxiaozhu.db` 并写入 5 条示例班级资料；删掉该文件即清空所有数据。

### 方式 B：源码运行

```bash
cd app
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env      # 填入 DEEPSEEK_API_KEY
uvicorn main:app --reload --port 8000
```

Windows 下也可直接双击 `app/启动.bat`（自动建 venv、装依赖、起服务、开浏览器）。

## 四、架构

```
接入层    浏览器 / 班委电脑 / 硬件班牌（规划）
前端层    原生 HTML + CSS + JS，四页签单页，fetch + 30 秒轮询
应用层    FastAPI 单进程，21 条路由，Pydantic 入参校验
智能体层  解析 Agent + 答疑 Agent + 规则兜底
数据层    SQLite 单文件 5 表（WAL + 7 索引）＋ DeepSeek API ＋ .env
```

![分层架构](assets/01_architecture.png)

**三个"不做"的选型**：不引前端框架、不用向量库、不起消息中间件。
理由都是同一个——三个人 14 天，复杂度要花在「字段准不准」上，不是花在运维上。

## 五、两个关键设计

### 1. 字段级原文溯源

模型对每个字段必须交出 `evidence`（原文里的那一句）。后端拿它去原文做**逐字子串匹配**，
对不上就把该字段置空、置信度归零；置信度 < 0.75 标黄「待确认」，且不计入整体置信度。

```python
# llm.py
for k in FIELDS:
    ev = (data.get("evidence") or {}).get(k)
    if isinstance(ev, str) and ev.strip() and ev.strip() in text:
        evidence[k] = ev.strip()
    else:
        evidence[k] = None      # 出处不成立 → 该字段不采信
```

原则：**宁可让用户手填，也不让"看起来对但没依据"的内容进卡片。**

### 2. 三层降级

| 层级 | 触发 | 做法 |
| --- | --- | --- |
| 一级 结构修复 | 返回带 \`\`\`json 包裹 | 剥壳 → 截取首尾花括号重试；请求端 `json_object` |
| 二级 规则抽取 | 仍解析不出 JSON | 正则抓日期 / 地点 / 材料，置信度统一 0.4 |
| 三级 接口失败 | 超时 / 401 / 402 / 断网 | 保留原文 + 中文提示 + 可重试 |

**页面永远有结果，结果永远标着它的可信度。**

## 六、目录结构

```
banxiaozhu/
├─ app/                     源码（后端约 2.7k 行 + 前端约 1.3k 行）
│  ├─ main.py               21 条路由与请求模型
│  ├─ db.py                 5 张表 DDL、索引、提醒扫描 SQL
│  ├─ llm.py                DeepSeek 封装、JSON 修复、evidence 校验、多模态识图、正则兜底
│  ├─ prompts.py            解析 / 答疑 / OCR 三套提示词
│  ├─ scheduler.py          守护线程，每 60 秒扫描提醒
│  ├─ config.py             .env 读取与置信度阈值
│  ├─ run_app.py            本地启动入口（端口占用自动顺延）
│  ├─ seed.py               演示数据（5 通知 / 3 待办 / 5 资料），--reset 先备份再清库
│  ├─ backup_db.py          SQLite backup API 一致性备份，保留最近 7 份
│  ├─ eval.py               评测脚本（--rules-only 可离线跑，口径写在文件头）
│  ├─ 评测集.csv             30 条脱敏通知 + 人工标准答案，每条带 ref_date
│  ├─ tests/                52 条用例（db / llm / parse / api）
│  ├─ static/               index.html / app.js / style.css
│  ├─ requirements.txt      运行时依赖（精确版本，全新 venv 装过并跑过用例）
│  ├─ dev-requirements.txt  测试依赖
│  ├─ build.spec / build.bat  PyInstaller 打包
│  └─ 启动.bat              Windows 一键启动
├─ docs/                    三份设计文档（系统 / 数据库 / 原型）+ Alpha vlog
├─ assets/                  设计图与原型截图
├─ prototype/index.html     16 屏可点击原型（单文件，双击即用）
├─ 班小助-Alpha冲刺答辩.pptx  答辩演示文稿
├─ README.md
├─ COLLAB.md                团队协作记录
└─ RELEASE_NOTES.md
```

## 七、文档索引

| 文档 | 说明 |
| --- | --- |
| [系统设计说明书](docs/智班工坊_系统设计说明书.pdf) | 总体设计、接口设计、活动 / 时序 / 协作图、出错处理 |
| [数据库设计说明书](docs/智班工坊_数据库设计说明书.pdf) | 概念（ER）、逻辑（3NF）、物理（索引 / 容量）、完整 DDL |
| [原型设计说明书](docs/智班工坊_原型设计说明书.pdf) | 前台 10 屏 + 后台 6 屏，逐屏交互规则 |
| [COLLAB.md](COLLAB.md) | 按周计划、分工表、协作过程记录 |

## 八、开发约定

- 分支：`main` 只放可运行版本；功能开发走 `feat/<姓名>`；合并前至少一人 review
- 提交：写"做了什么 + 为什么"，例如 `fix: evidence 不在原文时置空字段，防止编造出处`
- 密钥：只读 `.env`，`.gitignore` 已排除 `.env` 与 `*.db`

## 九、版本

| 版本 | 内容 |
| --- | --- |
| `v1.0.0-beta` | Beta 冲刺交付：在 Alpha 基础上补截图 OCR、字段纠错闭环、身份与权限、解析质量度量；冻结日修掉 3 处登记缺陷 |
| `v1.0.0-alpha` | Alpha 冲刺交付：通知解析、字段级溯源、待办、三级提醒、有依据问答 |
| 设计阶段 | 需求规格说明书、系统 / 数据库 / 原型设计说明书、16 屏可点击原型 |

详见 [RELEASE_NOTES.md](RELEASE_NOTES.md)。

## 十、可点击原型

- 在线预览：https://yangyang254.github.io/banxiaozhu/prototype/
- 本地打开：`prototype/index.html`（单文件，双击即可，16 屏互相跳转）
