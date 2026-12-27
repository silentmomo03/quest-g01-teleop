"""构建已签名的 Quest G01 启动器，或单独构建连接验证 APK。"""

import argparse
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import zipfile
from pathlib import Path

from build_tools import LOCAL, SRC, AndroidTools, add_sdk_argument, receiver_host, run


def pairing_assets(directory):
    # Keep the robot's private key out of the APK, even for a combined PEM file.
    certificate = (directory / "receiver.crt").read_bytes().strip()
    if not re.fullmatch(
        rb"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----",
        certificate,
    ):
        raise ValueError("receiver.crt 应仅包含一张 PEM 格式的接收器证书")
    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(
        cadata=certificate.decode("ascii")
    )
    token = (directory / "pair.txt").read_bytes().strip()
    if not re.fullmatch(rb"[A-Za-z0-9_-]{24,80}", token):
        raise ValueError("pair.txt 应包含 24 至 80 个字母、数字、下划线或短横线")
    return {"receiver.crt": certificate + b"\n", "pair.txt": token}


def sign(tools, base, work, args):
    aligned = work / "aligned.apk"
    signed = work / "signed.apk"
    run(tools.executable("zipalign"), "-f", "4", base, aligned)
    signer = [tools.java, "-jar", tools.tools / "lib/apksigner.jar"]
    options = ["--ks", args.keystore]
    if args.key_alias:
        options += ["--ks-key-alias", args.key_alias]
    # By default apksigner prompts for the password interactively. CI may supply
    # the environment variable names below without putting passwords in argv.
    if os.getenv("QUEST_KEYSTORE_PASSWORD"):
        options += ["--ks-pass", "env:QUEST_KEYSTORE_PASSWORD"]
    if os.getenv("QUEST_KEY_PASSWORD"):
        options += ["--key-pass", "env:QUEST_KEY_PASSWORD"]
    run(*signer, "sign", *options, "--out", signed, aligned)
    run(*signer, "verify", "--verbose", signed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(signed, args.output)


def build(args, work):
    tools = AndroidTools(args.sdk)
    tests = SRC.parent / "tests"
    if args.connection_check:
        assets = {}
        manifest = tests / "connection-instrumentation.xml"
        dex = tools.compile(work, [tests / "ConnectionInstrumentation.java"])
    else:
        assets = pairing_assets(args.pair_dir)
        manifest = SRC / "AndroidManifest.xml"
        dex = tools.compile(work, sorted(SRC.glob("*.java")), args.receiver_host)

    base = work / "base.apk"
    resources = work / "resources.zip"
    aapt2 = tools.executable("aapt2")
    run(aapt2, "compile", "--dir", SRC / "res", "-o", resources)
    run(aapt2, "link", "-o", base, "-I", tools.platform, "--manifest", manifest, "-R", resources)
    with zipfile.ZipFile(base, "a") as apk:
        apk.write(dex, "classes.dex")
        for name, data in assets.items():
            apk.writestr("assets/" + name, data)
    sign(tools, base, work, args)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="默认交互输入签名密码。自动构建可设置 QUEST_KEYSTORE_PASSWORD 和可选的 QUEST_KEY_PASSWORD。",
    )
    add_sdk_argument(parser)
    parser.add_argument("--pair-dir", type=Path, help="配对目录，包含 receiver.crt 和 pair.txt")
    parser.add_argument("--receiver-host", type=receiver_host, help="证书对应的 G01 地址，不含端口")
    parser.add_argument(
        "--keystore", type=Path, required=True, help="本地签名文件，更新和验证需使用原签名"
    )
    parser.add_argument("--key-alias", help="签名密钥别名，签名文件仅有一把密钥时可省略")
    parser.add_argument("--output", type=Path, help="输出 APK 文件，默认位于 local/ 下")
    parser.add_argument(
        "--connection-check", action="store_true", help="仅构建连接验证 APK，无需配对文件和地址"
    )
    args = parser.parse_args()
    if not args.connection_check and not (args.pair_dir and args.receiver_host):
        parser.error("构建启动器需要 --pair-dir 和 --receiver-host")
    if not args.keystore.is_file():
        parser.error(f"签名文件不存在：{args.keystore}")
    if args.output is None:
        args.output = LOCAL / (
            "ConnectionCheck.apk" if args.connection_check else "Quest-G01-Teleop.apk"
        )
    if args.output.suffix.lower() != ".apk":
        parser.error("--output 需指定 .apk 文件")
    try:
        with tempfile.TemporaryDirectory() as temp:
            build(args, Path(temp))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"构建失败：{error}\n")
    print(f"已生成 {args.output}")
    if not args.connection_check:
        print("启动器含配对令牌，请勿上传或公开分发。")


if __name__ == "__main__":
    main()
