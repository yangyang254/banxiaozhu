"""
run_app.py —— 「免安装版」的启动器（双击 班小助.exe 就是跑这个文件）

和开发时用 `uvicorn main:app --reload` 的区别：
  1. 不能靠命令行参数，所以在代码里直接调 uvicorn.run()；
  2. 要自己把工作目录切到 exe 旁边，保证 .env 和 banxiaozhu.db 落在 exe 同目录
     （而不是 PyInstaller 的临时解压目录，那个目录退出就删）；
  3. 8000 被占用时自动换一个端口，并把实际地址打印出来；
  4. 自动打开浏览器，省得用户自己复制网址。
"""
import os
import socket
import sys
import threading
import time
import webbrowser

# ---- 1. 打包后：把“当前目录”切到 exe 所在文件夹 ----
FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    BASE = os.path.dirname(os.path.abspath(sys.executable))
    os.chdir(BASE)                  # .env / *.db 都相对这里
    sys.path.insert(0, BASE)

import uvicorn                      # noqa: E402  （必须在 sys.path 调整之后导入）

from main import app                # noqa: E402

START_PORT = 8000
MAX_TRIES = 20


def port_is_free(port: int) -> bool:
    """能连上说明有人占了；连不上说明空闲"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def pick_port() -> int:
    for p in range(START_PORT, START_PORT + MAX_TRIES):
        if port_is_free(p):
            return p
    return START_PORT


def open_browser_later(url: str) -> None:
    def _open():
        time.sleep(2.5)             # 等服务真起来再开，避免先看到“无法访问”
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()


def main() -> None:
    port = pick_port()
    url = f"http://127.0.0.1:{port}"

    print("=" * 52)
    print("   班小助 BanXiaoZhu  校园事务智能体助手")
    print("=" * 52)
    print(f"   访问地址：{url}")
    print("   浏览器会自动打开；关掉本窗口 = 停止服务")
    print("   数据保存在本文件夹的 banxiaozhu.db（拷走即备份）")
    print("=" * 52)
    print()

    open_browser_later(url) if not os.environ.get("BXZ_NO_BROWSER") else None
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")

    # uvicorn 正常退出（Ctrl+C / 关窗口）后走到这里
    print()
    print("服务已停止。")
    if FROZEN:
        try:
            input("按回车键关闭窗口 ...")
        except EOFError:
            pass


if __name__ == "__main__":
    main()
