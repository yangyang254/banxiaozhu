"""
backup_db.py —— 数据库备份脚本（beta 冲刺新增）

为什么需要它？
    banxiaozhu.db 就是整个系统的全部数据。以前备份靠“把 .db 拷一份”，
    但 SQLite 一旦开启 WAL，最近的写入还留在 banxiaozhu.db-wal 里，
    只拷主文件会丢掉最后几条待办和提醒。
    所以这里改用 SQLite 官方的 backup API：它在读事务里取一致快照，
    WAL 中尚未合并的内容也会一起备走，不会出现“备了个半截库”。

用法：
    python backup_db.py              # 备份一次，并清理旧备份
    python backup_db.py --keep 30    # 保留最近 30 份

默认行为：
    备份目录 = 数据库所在目录下的 backup/，保留最近 7 份。
    Docker 部署时 BXZ_DB_DIR=/app/data，备份会落在 /app/data/backup/，
    已经在数据卷里，删容器不丢。

怎么定时：
    Windows  → 任务计划程序，每天 22:00 执行 python backup_db.py
    Docker   → docker compose exec app python backup_db.py（或加 cron 容器）
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_DIR = os.getenv("BXZ_DB_DIR") or BASE_DIR
DB_PATH = os.path.join(DB_DIR, "banxiaozhu.db")
BACKUP_DIR = os.path.join(DB_DIR, "backup")
DEFAULT_KEEP = 7


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


def backup() -> str:
    if not os.path.exists(DB_PATH):
        raise FileNotFoundError(f"没找到数据库：{DB_PATH}")
    os.makedirs(BACKUP_DIR, exist_ok=True)

    name = f"banxiaozhu-{datetime.now():%Y%m%d-%H%M%S}.db"
    dst = os.path.join(BACKUP_DIR, name)

    src = sqlite3.connect(DB_PATH)
    out = sqlite3.connect(dst)
    try:
        with out:
            src.backup(out)  # 官方 backup API：一致快照，含 WAL 中未合并的写入
    finally:
        out.close()
        src.close()
    return dst


def prune(keep: int) -> list:
    files = sorted(
        (f for f in os.listdir(BACKUP_DIR) if f.startswith("banxiaozhu-") and f.endswith(".db")),
        reverse=True,  # 文件名带时间戳，倒序就是新→旧
    )
    removed = []
    for old in files[keep:]:
        path = os.path.join(BACKUP_DIR, old)
        os.remove(path)
        removed.append(old)
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="备份班小助的 SQLite 数据库")
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP, help="保留最近几份备份（默认 7）")
    args = parser.parse_args()

    try:
        dst = backup()
    except FileNotFoundError as e:
        print(f"[备份] {e}")
        print("[备份] 服务至少启动过一次才会有这个文件，先双击 启动.bat 跑一下。")
        return 1
    except sqlite3.Error as e:
        print(f"[备份] 备份失败（SQLite 报错）：{e}")
        return 1

    print(f"[备份] 完成：{dst}（{human(os.path.getsize(dst))}）")

    removed = prune(max(args.keep, 1))
    if removed:
        print(f"[备份] 清理旧备份 {len(removed)} 份，保留最近 {args.keep} 份")
    else:
        print(f"[备份] 当前备份数未超过 {args.keep} 份，无需清理")
    return 0


if __name__ == "__main__":
    sys.exit(main())
