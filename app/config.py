"""
config.py —— 读配置（.env 文件）

.env 里一行一个配置，格式：KEY=VALUE
为什么不用 python-dotenv？为了少一个依赖，也让你看清“读环境变量”到底是怎么回事。

【打包成 exe 之后】程序被 PyInstaller 打成了一个可执行文件，__file__ 指向的是
解压出来的临时目录，而 .env 应该跟着 exe 走。所以这里先判断“是不是被打包过”。
"""
import os
import sys


def app_dir():
    """程序“应该把 .env、数据库放哪”：打包后 = exe 所在目录；源码运行时 = 本文件目录"""
    if getattr(sys, "frozen", False):          # PyInstaller 打包后，这个属性为 True
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


# 项目根目录，.env 就放在这里
ROOT = app_dir()
ENV_PATH = os.path.join(ROOT, ".env")

# 置信度阈值：低于这个值的字段，界面上标“待确认”
CONF_THRESHOLD = 0.75


def load_env():
    """把 .env 里的内容读进环境变量。已经存在的环境变量不覆盖（方便部署时用系统变量）"""
    if not os.path.exists(ENV_PATH):
        return
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)
