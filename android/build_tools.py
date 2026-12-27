"""Common Android SDK and Java compilation steps for the launcher and tunnel probe."""

import argparse
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

SRC = Path(__file__).resolve().parent
LOCAL = SRC.parent / "local"


def receiver_host(value):
    # The manager and receiver add their own ports. Neither accepts a URL here.
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,253}", value):
        raise argparse.ArgumentTypeError("请填写接收器 IPv4 地址或主机名，不含协议和端口")
    return value


def add_sdk_argument(parser):
    parser.add_argument(
        "--sdk",
        type=Path,
        default=os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT"),
        help="Android SDK 根目录，默认使用 ANDROID_HOME 或 ANDROID_SDK_ROOT",
    )


def run(*command):
    subprocess.run(list(map(str, command)), check=True)


class AndroidTools:
    def __init__(self, sdk):
        if not sdk:
            raise ValueError("请设置 ANDROID_HOME，或传入 --sdk 指定 Android SDK 目录")
        self.platform = sdk / "platforms/android-35/android.jar"
        self.tools = sdk / "build-tools/35.0.1"
        self.d8 = self.tools / "lib/d8.jar"
        self.stubs = self.tools / "core-lambda-stubs.jar"
        for path in (self.platform, self.d8, self.stubs):
            if not path.is_file():
                raise ValueError(
                    f"缺少 {path}，请安装 Android SDK Platform 35 和 Build Tools 35.0.1"
                )
        java_home = os.getenv("JAVA_HOME")
        java_bin = str(Path(java_home) / "bin") if java_home else None
        self.java = shutil.which("java", path=java_bin)
        self.javac = shutil.which("javac", path=java_bin)
        if not self.java or not self.javac:
            raise ValueError("请安装 JDK 并设置 JAVA_HOME，或将 java 和 javac 加入 PATH")

    def executable(self, name):
        return self.tools / (name + ".exe" if os.name == "nt" else name)

    def compile(self, work, sources, host=None):
        sources = list(sources)
        if host is not None:
            config = work / "ReceiverConfig.java"
            config.write_text(
                "package local.questg1.launcher;\n"
                "final class ReceiverConfig { static final String HOST = "
                + json.dumps(host)
                + "; }\n",
                encoding="utf-8",
            )
            sources.append(config)
        classes = work / "classes"
        dex = work / "dex"
        classes.mkdir()
        dex.mkdir()
        run(
            self.javac,
            "-encoding",
            "UTF-8",
            "-source",
            "8",
            "-target",
            "8",
            "-bootclasspath",
            os.pathsep.join(map(str, (self.platform, self.stubs))),
            "-d",
            classes,
            *sources,
        )
        archive = work / "classes.jar"
        with zipfile.ZipFile(archive, "w") as jar:
            for file in sorted(classes.rglob("*.class")):
                jar.write(file, file.relative_to(classes))
        run(
            self.java,
            "-cp",
            self.d8,
            "com.android.tools.r8.D8",
            "--min-api",
            "29",
            "--lib",
            self.platform,
            "--output",
            dex,
            archive,
        )
        return dex / "classes.dex"
