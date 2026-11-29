"""
scheduler.py —— 定时提醒（后台线程，每分钟扫一次）

为什么要后台线程？
  提醒的本质是「到点了要主动推」，而不是「用户打开页面才检查」。
  这里用最简单的做法：进程启动时起一个 daemon 线程，睡 60 秒扫一次表。

daemon=True 的意思是：主程序退出，这个线程自动跟着死，不会卡住 uvicorn。
"""
import threading
import time
import traceback

import db

SCAN_INTERVAL = 60  # 秒。想更精确可以改小，代价是多查几次表（SQLite 扛得住）

_started = False


def _loop():
    while True:
        try:
            n = db.scan_reminders()
            if n:
                print(f"[提醒] 新生成 {n} 条提醒", flush=True)
        except Exception:
            # 后台线程里出错不能让它死，否则提醒就再也不工作了
            print("[提醒] 扫描出错：", flush=True)
            traceback.print_exc()
        time.sleep(SCAN_INTERVAL)


def start():
    global _started
    if _started:
        return
    _started = True
    t = threading.Thread(target=_loop, name="reminder-scanner", daemon=True)
    t.start()
    print(f"[提醒] 后台扫描已启动，每 {SCAN_INTERVAL} 秒一次", flush=True)
