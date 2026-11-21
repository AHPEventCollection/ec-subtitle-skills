"""Produce the editor's duration/peaks sidecar from the actual delivered media."""
import array
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from common import file_sha256


def waveform(video, path, ffmpeg, previous):
    video_hash = file_sha256(video)
    if (previous.get("wave_media_sha256") == video_hash and path.is_file()
            and previous.get("waveform_sha256") == file_sha256(path)):
        return {key: previous[key] for key in ("waveform_sha256", "wave_media_sha256")} | {"waveform": str(path)}
    probe = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    info = subprocess.check_output([str(probe), "-v", "error", "-show_entries", "format=duration",
                                    "-of", "json", str(video)])
    duration = float(json.loads(info)["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("波形时长无效")
    count = max(2, min(500000, math.ceil(duration * 40)))
    samples = round(duration * 8000)
    cmd = [str(ffmpeg), "-nostdin", "-v", "error", "-i", str(video), "-map", "0:a:0",
           "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    peaks = []
    received = 0
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as process:
        for i in range(count):
            size = round(samples * (i + 1) / count) - round(samples * i / count)
            pcm = array.array("h", process.stdout.read(size * 2))
            if sys.byteorder != "little":
                pcm.byteswap()
            received += len(pcm)
            peaks.append(max(map(abs, pcm), default=0))
        while process.stdout.read(65536):
            pass
        if process.wait() or not received:
            raise ValueError("波形音轨解码失败")
    maximum = max(peaks) or 1
    data = {"duration": duration, "peaks": [round(x / maximum, 4) for x in peaks]}
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
        name = Path(tmp.name)
    try:
        name.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        if not path.exists():
            os.link(name, path)
        if json.loads(path.read_text(encoding="utf-8-sig")) != data:
            raise FileExistsError(f"现有波形不同，保留文件：{path}")
    finally:
        name.unlink(missing_ok=True)
    return {"waveform": str(path), "waveform_sha256": file_sha256(path), "wave_media_sha256": video_hash}
