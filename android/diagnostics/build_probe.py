"""构建限时 TLS 隧道诊断 DEX。该命令不会安装或启动程序。"""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_tools import LOCAL, SRC, AndroidTools, add_sdk_argument, receiver_host


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_sdk_argument(parser)
    parser.add_argument(
        "--receiver-host", type=receiver_host, required=True, help="证书对应的 G01 地址"
    )
    parser.add_argument("--output", type=Path, default=LOCAL / "diagnostics/classes.dex")
    args = parser.parse_args()
    if args.output.suffix.lower() != ".dex":
        parser.error("--output 需指定 .dex 文件")
    sources = [
        SRC / "diagnostics/TunnelProbe.java",
        SRC / "G1Tunnel.java",
        SRC / "ReceiverTls.java",
        SRC / "RelayActivity.java",
    ]
    try:
        with tempfile.TemporaryDirectory() as temp:
            dex = AndroidTools(args.sdk).compile(Path(temp), sources, args.receiver_host)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dex, args.output)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"构建失败：{error}\n")
    print(f"已生成 {args.output}")


if __name__ == "__main__":
    main()
