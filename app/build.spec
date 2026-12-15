# -*- mode: python ; coding: utf-8 -*-
"""
build.spec —— PyInstaller 打包配置（免安装版 exe）

用法：
    pyinstaller build.spec --noconfirm --clean
    或直接运行 build.bat

为什么要有这个文件，而不是命令行一行敲完：
  1. uvicorn 靠字符串查表导入自己的实现模块（"uvicorn.loops.auto:auto_loop_setup"），
     PyInstaller 的静态分析看不见这类导入，不显式声明就会打出
     "ModuleNotFoundError: No module named 'uvicorn.loops.auto'" 的 exe。
  2. static/ 是数据文件不是代码，默认不会被打包进去，
     漏了它 exe 打开就是白屏（StaticFiles 找不到目录直接报错）。
  3. 配置要能被 review。命令行参数只活在聊天记录里，换台机器就重现不出来。
"""
import os

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

# spec 文件自身所在目录（= app/），不依赖执行时的 cwd
APP_DIR = SPECPATH  # noqa: F821  PyInstaller 注入的全局变量

# ---------------------------------------------------------------- 1. 数据文件
# static/ 整个目录原样搬进 exe 内部的 static/，运行时由 main._res_dir() 定位
datas = [(os.path.join(APP_DIR, "static"), "static")]

# 有些库运行时用 importlib.metadata 读自己的版本号（拿不到会抛 PackageNotFoundError）。
# PyInstaller 默认不带 dist-info 目录，所以显式把这些元数据复制进去。
for _pkg in ("fastapi", "starlette", "uvicorn", "pydantic"):
    try:
        datas += copy_metadata(_pkg)
    except Exception:
        pass  # 元数据缺失不该拦住打包，运行时真需要它再补

# 注意：.env 和 *.db 故意不在这里。
# 它们属于"用户数据 / 密钥"，应该由使用者放在 exe 同目录，绝不能打进安装包 ——
# 打进去的话，你调试用的 DeepSeek Key 会跟着 exe 一起发给全班。

# ---------------------------------------------------------------- 2. 隐藏导入
# uvicorn 的实现模块是字符串查表导入的，静态分析看不见：
#   LOOP_SETUPS["auto"]    -> uvicorn.loops.auto
#   HTTP_PROTOCOLS["auto"] -> uvicorn.protocols.http.auto
#   WS_PROTOCOLS["auto"]   -> uvicorn.protocols.websockets.auto
# 全量收集比逐个列举稳：将来 uvicorn 多一个可选后端，这里不用跟着改。
hiddenimports = collect_submodules("uvicorn")

# ---------------------------------------------------------------- 3. 排除项
# 只把运行时要用的东西打进 exe；测试框架和调试期临时装的库不带（体积、启动时间）
excludes = [
    "pytest",
    "PIL",        # #9 调试时造测试截图用的，应用代码不 import
    "tkinter",
    "pydoc",
]

# ---------------------------------------------------------------- 4. 构建
a = Analysis(
    ["run_app.py"],      # 入口 =「免安装版」启动器：自动开浏览器、端口被占自动换、切 cwd
    pathex=[APP_DIR],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    # 用 ASCII 名而不是「班小助.exe」：这个文件会被压缩包/网盘互相传递，
    # 非 ASCII 文件名在解压、杀毒白名单、快捷方式里都可能出岔子。
    # 想让它显示成中文，直接重命名即可，exe 的行为与文件名无关。
    name="banxiaozhu",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,       # UPX 压缩过的 exe 常被杀毒软件误报，演示前不值得冒这个险
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,    # 保留控制台：关窗口 = 停服务，用户一眼看得懂
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
