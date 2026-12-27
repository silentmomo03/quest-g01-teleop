"""Jetson GStreamer RGB pipes. Dedicated fds keep driver stdout out of image bytes."""

import os
import shutil
import subprocess
import tempfile


def available():
    return os.name == "posix" and shutil.which("gst-launch-1.0") is not None


class VideoPipe:
    def __init__(self, command, reading):
        self.closed = False
        read_fd, write_fd = os.pipe()
        try:
            import fcntl

            fcntl.fcntl(write_fd, fcntl.F_SETPIPE_SZ, 1024 * 1024)
        except (ImportError, OSError):
            pass
        child_fd = write_fd if reading else read_fd
        self.log = tempfile.TemporaryFile()
        try:
            self.process = subprocess.Popen(
                ["gst-launch-1.0", "-q", *command(child_fd)],
                pass_fds=(child_fd,),
                stdout=self.log,
                stderr=self.log,
                stdin=subprocess.DEVNULL,
            )
        except BaseException:
            os.close(read_fd)
            os.close(write_fd)
            self.log.close()
            raise
        os.close(child_fd)
        self.pipe = os.fdopen(read_fd if reading else write_fd, "rb" if reading else "wb")

    def error(self):
        self.log.seek(0)
        return self.log.read()[-2000:].decode(errors="replace")

    def close(self, abort=False):
        if self.closed:
            return
        self.closed = True
        try:
            self.pipe.close()
        except BrokenPipeError:
            pass
        if abort and self.process.poll() is None:
            self.process.terminate()
        try:
            code = self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise RuntimeError("硬件视频管道未正常结束")
        finally:
            message = self.error()
            self.log.close()
        if code and not abort:
            raise RuntimeError("硬件视频处理失败：" + message)


class Decoder(VideoPipe):
    def __init__(self, path, width, height):
        self.width, self.height = width, height
        super().__init__(
            lambda fd: [
                "filesrc",
                "location=" + str(path),
                "!",
                "h265parse",
                "!",
                "nvv4l2decoder",
                "!",
                "nvvidconv",
                "!",
                "video/x-raw,format=RGBA",
                "!",
                "videoconvert",
                "!",
                "video/x-raw,format=RGB",
                "!",
                "fdsink",
                "fd=" + str(fd),
                "sync=false",
            ],
            True,
        )

    def frame(self):
        import numpy as np

        size = self.width * self.height * 3
        data = self.pipe.read(size)
        if len(data) != size:
            raise RuntimeError("硬件解码帧不完整：" + self.error())
        return np.frombuffer(data, dtype=np.uint8).reshape(self.height, self.width, 3)


class Encoder(VideoPipe):
    def __init__(self, path, width, height):
        # Hardware bitrate control differs from libx264 CRF; validate image quality separately.
        bitrate = 4000000 if width >= 1000 else 2000000
        super().__init__(
            lambda fd: [
                "fdsrc",
                "fd=" + str(fd),
                "blocksize=" + str(width * height * 4),
                "!",
                "rawvideoparse",
                "format=rgba",
                "width=" + str(width),
                "height=" + str(height),
                "framerate=30/1",
                "!",
                "nvvidconv",
                "!",
                "video/x-raw(memory:NVMM),format=NV12",
                "!",
                "nvv4l2h264enc",
                "bitrate=" + str(bitrate),
                "iframeinterval=2",
                "idrinterval=2",
                "num-B-Frames=0",
                "insert-sps-pps=true",
                "!",
                "h264parse",
                "!",
                "mp4mux",
                "trak-timescale=15360",
                "!",
                "filesink",
                "location=" + str(path),
            ],
            False,
        )

    def write(self, image):
        import numpy as np

        rgba = np.empty((*image.shape[:2], 4), dtype=np.uint8)
        rgba[:, :, :3] = image
        rgba[:, :, 3] = 255
        try:
            self.pipe.write(memoryview(rgba).cast("B"))
        except BrokenPipeError:
            raise RuntimeError("硬件编码管道退出：" + self.error()) from None
