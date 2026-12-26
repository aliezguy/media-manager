"""Run a single CD2 rapid upload probe using the project's CD2 settings."""

import argparse
import logging
import sys
from pathlib import Path

import grpc

from services.cd2_service import CD2Client


def main() -> int:
    parser = argparse.ArgumentParser(description="单文件 CD2 秒传验证，默认只发送文件哈希。")
    parser.add_argument("source", type=Path, help="已下载完成的本地文件")
    parser.add_argument("target_dir", help="CD2 中现有的 115 目标目录")
    parser.add_argument(
        "--allow-verification-reads", action="store_true", help="允许 CD2 读取前缀和一次校验片段，合计最多 512 KiB"
    )
    parser.add_argument("--keep-name", action="store_true", help="使用源文件名，目标已有同名时退出")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    client = CD2Client()
    try:
        client.login()
        result = client.probe_rapid_upload(
            args.source.expanduser(), args.target_dir,
            allow_verification_reads=args.allow_verification_reads, keep_name=args.keep_name,
        )
    except grpc.RpcError as exc:
        print(f"CD2 请求失败（{exc.code().name}）", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"验证失败，{exc}", file=sys.stderr)
        return 1
    finally:
        client.close()

    if result is None:
        print("CD2 的字节请求超出此次验证允许的范围，任务已取消。")
        return 2
    print(f"秒传成功，已确认目标文件 {result}，未完整传输文件。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
