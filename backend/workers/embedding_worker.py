import argparse
import time

from ..config import settings
from ..database import initialize
from ..jobs import run_once


def main():
    parser = argparse.ArgumentParser(description="处理 CyberShelf 的向量索引同步任务")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="最多处理一项到期任务")
    mode.add_argument("--drain", action="store_true", help="处理当前到期的任务后退出")
    args = parser.parse_args()
    config = settings()
    initialize(config["DB_PATH"])
    if args.once:
        print(f"已领取任务数 {int(run_once(config))}", flush=True)
        return
    if args.drain:
        count = 0
        while run_once(config):
            count += 1
        print(f"已领取任务数 {count}", flush=True)
        return

    print("向量同步 Worker 已启动。按 Ctrl+C 停止。", flush=True)
    while True:
        try:
            if not run_once(config):
                time.sleep(1)
        except KeyboardInterrupt:
            print("向量同步 Worker 已停止。", flush=True)
            return
        except Exception as error:
            print(f"任务处理失败：{type(error).__name__}: {error}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    main()
