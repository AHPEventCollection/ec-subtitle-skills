"""Batch sparse frame requests and inspect native PTS for fixed captions."""
import bisect
import math
from pathlib import Path
import re
import subprocess
import tempfile

from structure_timing import write_tsv, read_tsv


def _times(log):
    log.seek(0)
    return [int(v)/1_000_000 for v in re.findall(rb"Parsed_showinfo[^\n]*?\bn:\s*\d+\s+pts:\s*(-?\d+)",log.read())]


def sample(source, ffmpeg, points, *, files=None):
    """One decode per batch, map duplicate requests to the same decoded frame."""
    result = {}
    requests = sorted(set(points))
    if not requests:
        return []
    with tempfile.TemporaryDirectory(prefix="mv-frames-") as tmp:
        for first in range(0,len(requests),200):
            batch = requests[first:first+200]
            start = max(0,batch[0]-.2)
            expr = "+".join(f"gte(t,{t:.6f})*(isnan(prev_t)+lt(prev_t,{t:.6f}))" for t in batch)
            filters = f"select='{expr}',settb=AVTB,showinfo,"
            if files is not None:
                filters += "scale=960:-2"
                dest = ["-q:v","3",str(Path(tmp)/"%04d.jpg")]
            else:
                filters += "crop=iw:ih*0.38:0:ih*0.62,scale=160:64,format=gray"
                dest = ["-f","rawvideo","-"]
            with tempfile.TemporaryFile() as log:
                p = subprocess.run([str(ffmpeg),"-nostdin","-hide_banner","-nostats","-y",
                    "-ss",str(start),"-copyts","-start_at_zero","-i",str(source),
                    "-an","-sn","-to",str(batch[-1]+.4),"-vf",filters,"-fps_mode","passthrough",*dest],
                    check=True,stdout=subprocess.PIPE,stderr=log)
                times = _times(log)
            for t in batch:
                i = bisect.bisect_left(times,t-1e-6)
                if i>=len(times):
                    raise ValueError(f"片源在{t:.6f}秒后缺少目标帧")
                if files is not None:
                    result[t] = (times[i],(Path(tmp)/f"{i+1:04d}.jpg").read_bytes())
                else:
                    frame = p.stdout[i*10240:(i+1)*10240]
                    if len(frame)!=10240:
                        raise ValueError("字幕区亮度采样不完整")
                    result[t] = sum(frame)/len(frame)
    if files is not None:
        for file,t in zip(files,points,strict=True):
            file.write_bytes(result[t][1])
        return [result[t][0] for t in points]
    return [result[t] for t in points]


def frame_time(previous, current):
    """ASS time must be after the preceding PTS and no later than this one."""
    result = math.floor(current*100+1e-8)/100
    if not 0<=result<=current+1e-9 or previous>=result:
        raise ValueError("相邻画面间无可用ASS厘秒，须单独复核")
    return result


def mask_runs(masks):
    from PIL import ImageChops
    # Keep only one reference mask, even for a full song with moving scenery.
    runs, ref = [], None
    count = 0
    for i,mask in enumerate(masks):
        count += 1
        size = mask.histogram()[255]
        if size<35 or size>mask.width*mask.height*.48:
            ref = None
            continue
        if ref is not None:
            shared = ImageChops.darker(ref,mask).histogram()[255]
            if 2*shared >= .64*(size+total):
                runs[-1][1] = i
                continue
        ref,total = mask,size
        runs.append([i,i])
    return count,runs


def boundaries(count, runs, times):
    if count!=len(times) or any(a>=b for a,b in zip(times,times[1:])):
        raise ValueError("逐帧PTS与字幕区域不匹配")
    rows = []
    for a,b in runs:
        if b-a<2 or not a or b+1==len(times):
            continue
        rows.append(dict(index=len(rows)+1,start_pts=times[a],end_pts_exclusive=times[b+1],
                         previous_start_pts=times[a-1],last_visible_pts=times[b],frames=b-a+1))
    return rows


def detect(mv, source, info, ffmpeg, roi, start, end, dark=False):
    """Detect persistent high-contrast glyphs. Static scenery is still a candidate."""
    from PIL import Image
    x,y,w,h = (int(v) for v in roi.split(","))
    end = info.duration if end is None else end
    if not (x>=0 and y>=0 and w>=16 and h>=8 and x+w<=info.width and y+h<=info.height
            and 0<=start<end<=info.duration+.001):
        raise ValueError("固定字幕区域或时间无效")
    width,height=384,64
    lut = [255 if (v<50 if dark else v>205) else 0 for v in range(256)]
    def masks(stream):
        while data:=stream.read(width*height):
            yield Image.frombytes("L",(width,height),data).point(lut)

    with tempfile.TemporaryFile() as log:
        filters = f"crop={w}:{h}:{x}:{y}:exact=1,scale={width}:{height},format=gray,settb=AVTB,showinfo"
        with subprocess.Popen([str(ffmpeg),"-hide_banner","-nostdin","-nostats","-ss",str(start),
                "-copyts","-start_at_zero","-i",str(source),"-an","-sn","-to",str(end),
                "-vf",filters,"-fps_mode","passthrough","-f","rawvideo","-"],stdout=subprocess.PIPE,stderr=log) as proc:
            count,runs=mask_runs(masks(proc.stdout))
            if proc.wait():
                raise RuntimeError("固定字幕区域解码失败")
        times=_times(log)
    rows = boundaries(count,runs,times)
    stat=source.stat()
    for row in rows:
        row.update(roi=roi,size=stat.st_size,mtime_ns=stat.st_mtime_ns)
    path=mv/"review/picture-lyrics"/f"fixed-{x}-{y}-{w}-{h}-{round(start*1000)}-{round(end*1000)}{'-dark' if dark else ''}.tsv"
    write_tsv(path,rows,("index","start_pts","end_pts_exclusive","previous_start_pts","last_visible_pts",
                        "frames","roi","size","mtime_ns"))
    return path


def verified_times(mv, source, note, start, end):
    # Explicit evidence after checking the pair of frames at each transition.
    _,filename,index=note.split(":")
    if Path(filename).name!=filename or not filename.startswith("fixed-") or not filename.endswith(".tsv"):
        raise ValueError("固定字幕证据文件名无效")
    rows=read_tsv(mv/"review/picture-lyrics"/filename)
    row=next((r for r in rows if r["index"]==index),None)
    stat=source.stat()
    if not row or (int(row["size"]),int(row["mtime_ns"]))!=(stat.st_size,stat.st_mtime_ns):
        raise ValueError("固定字幕证据与片源不一致")
    a,b=float(row["start_pts"]),float(row["end_pts_exclusive"])
    if max(abs(a-start),abs(b-end))>.000501:
        raise ValueError("固定字幕时间与核定帧不一致")
    return frame_time(float(row["previous_start_pts"]),a),frame_time(float(row["last_visible_pts"]),b)
