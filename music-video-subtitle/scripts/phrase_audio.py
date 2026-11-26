"""Independent audio correspondence inside operator-specified repeated phrases.

Runs in the existing SOFA profile for numpy/librosa. It does not run SOFA,
download weights, classify singers, or modify any subtitle boundary.
"""
from __future__ import annotations

import itertools
import subprocess
import tempfile
from pathlib import Path

from common import find_source_video, probe_media, resolve_binary
from phrase_structure import fingerprint, group_rows, load_phrases
from structure_timing import normalized_events, read_tsv, timestamp, write_tsv


def assess_pair(a, b, check_a, check_b, hop):
    """Conservative feature-agreement gate, not a lyric correctness judgment."""
    import numpy as np

    # Ignore forced endpoints, which are not independent alignment evidence.
    inside = np.asarray(a[1:-1])
    if len(inside) < 8:
        return "candidate", "独立可比较锚点不足8个"
    errors = np.abs(np.asarray(b[1:-1])-np.interp(inside, check_a, check_b))
    slopes = np.diff(b)/np.diff(a)
    median = float(np.median(slopes))
    agreement = float(np.mean(errors <= 2*hop))
    reliable = agreement >= .9 and float(np.median(errors)) <= hop and bool(np.all(
        (slopes >= median/3) & (slopes <= median*3)))
    evidence = (f"色度与独立MFCC路径一致性{agreement:.1%}（2步长内），中位差{np.median(errors):.3f}秒；"
                f"步长{hop:.3f}秒；局部速度3倍检查{'通过' if np.all((slopes >= median/3) & (slopes <= median*3)) else '不通过'}；"
                "仅机器音频对应检查，未听校")
    return "reliable" if reliable else "candidate", evidence


def path_points(path, source_start: float, target_start: float,
                source_duration: float, target_duration: float, hop: float) -> tuple[list[float], list[float]]:
    """Collapse plateaus, retaining strictly increasing landmarks and real ends."""
    import numpy as np

    points = np.asarray(path)[::-1]
    a, b = [source_start], [target_start]
    # Sub-frame detail is not evidence; keep landmarks at least 250ms apart.
    for frame in range(1, int(source_duration/hop)):
        matches = points[points[:, 0] == frame, 1]
        if len(matches) == 0:
            continue
        x = source_start + frame*hop
        y = target_start + float(np.median(matches))*hop
        if x-a[-1] < .25 or y-b[-1] < .01:
            continue
        if x >= source_start+source_duration-.05 or y >= target_start+target_duration-.05:
            continue
        a.append(x)
        b.append(y)
    a.append(source_start+source_duration)
    b.append(target_start+target_duration)
    return a, b


def analyze_phrase_audio(mv_dir: Path) -> Path:
    import librosa
    import numpy as np

    output = mv_dir / "review" / "structure"
    plan = mv_dir / "review" / "phrases.tsv"
    events = normalized_events(read_tsv(output / "source-events.tsv"))
    source = find_source_video(mv_dir)
    duration = probe_media(source).duration
    rows = load_phrases(plan, events, duration)
    ffmpeg = resolve_binary("ffmpeg")
    pair_rows, report = [], ["重复乐句音频对应", "采用原片真实音轨的色度特征DTW，结果为映射候选，不自动认定曲式、歌者或字幕正确", ""]
    sr, hop_length = 16000, 800
    with tempfile.TemporaryDirectory(prefix="mv-phrase-audio-") as temporary:
        wav = Path(temporary) / "source.wav"
        subprocess.run([str(ffmpeg), "-v", "error", "-nostdin", "-y", "-copyts", "-i", str(source),
                        "-vn", "-ac", "1", "-af", f"aresample={sr}:async=1:first_pts=0",
                        "-ar", str(sr), "-c:a", "pcm_s16le", str(wav)], check=True)
        y, _ = librosa.load(str(wav), sr=sr, mono=True)
        cache = {}
        for row in rows:
            if not row["evidence"]:
                continue
            clip = y[round(row["start"]*sr):round(row["end"]*sr)]
            if len(clip) < 2048 or float(np.sqrt(np.mean(clip*clip))) < 1e-6:
                report.append(f"{row['label']}音频过短或近乎静音，保留局部核对")
                continue
            chroma = librosa.feature.chroma_stft(y=clip, sr=sr, n_fft=2048, hop_length=hop_length)
            mfcc = librosa.feature.mfcc(y=clip, sr=sr, n_mfcc=13, n_fft=2048, hop_length=hop_length)[1:]
            cache[(row["group"], row["occurrence"])] = (chroma, mfcc)
        for name, occurrences in group_rows(rows).items():
            for left, right in itertools.combinations(occurrences, 2):
                left_features, right_features = (cache.get((name, row["occurrence"])) for row in (left, right))
                if left_features is None or right_features is None:
                    continue
                x, left_mfcc = left_features
                z, right_mfcc = right_features
                # Bound quadratic DTW memory without cropping a long musical part.
                stride = max(1, int(np.ceil(max(x.shape[1], z.shape[1])/1600)))
                cost, path = librosa.sequence.dtw(X=x[:, ::stride], Y=z[:, ::stride], metric="euclidean",
                                                global_constraints=True, band_rad=.2)
                a, b = path_points(path, left["start"], right["start"],
                                   left["end"]-left["start"], right["end"]-right["start"],
                                   hop_length/sr*stride)
                score = float(cost[-1, -1])/max(1, len(path))
                scale = np.maximum(np.std(np.concatenate([left_mfcc, right_mfcc], axis=1), axis=1, keepdims=True), 1e-6)
                _, check_path = librosa.sequence.dtw(X=left_mfcc[:, ::stride]/scale,
                    Y=right_mfcc[:, ::stride]/scale, metric="euclidean", global_constraints=True, band_rad=.2)
                ca, cb = path_points(check_path, left["start"], right["start"],
                    left["end"]-left["start"], right["end"]-right["start"], hop_length/sr*stride)
                quality, quality_evidence = assess_pair(a, b, ca, cb, hop_length/sr*stride)
                pair_rows.append(dict(group=name, source=left["occurrence"], target=right["occurrence"],
                    source_points="|".join(f"{v:.6f}" for v in a),
                    target_points="|".join(f"{v:.6f}" for v in b),
                    mean_cost=f"{score:.6f}", resolution_seconds=f"{hop_length/sr*stride:.3f}",
                    quality=quality, quality_method="chroma-mfcc-v1", quality_evidence=quality_evidence))
                report.append(f"{left['label']} ↔ {right['label']}，{len(a)}个锚点，分析步长{hop_length/sr*stride:.3f}秒，平均距离{score:.3f}")
                report.append(f"  {timestamp(left['start'])}至{timestamp(left['end'])} ↔ {timestamp(right['start'])}至{timestamp(right['end'])}")
                report.append(f"  {quality} {quality_evidence}")
    write_tsv(output / "audio-pairs.tsv", pair_rows,
              ("group", "source", "target", "source_points", "target_points", "mean_cost", "resolution_seconds",
               "quality", "quality_method", "quality_evidence"))
    stat = source.stat()
    write_tsv(output / "audio-input.tsv", [dict(key=k, value=v) for k, v in {
        "plan": fingerprint(plan), "source": str(source.resolve()),
        "size": str(stat.st_size), "mtime_ns": str(stat.st_mtime_ns),
    }.items()], ("key", "value"))
    result = output / "audio-correspondence.txt"
    result.write_text("\n".join(report)+"\n", encoding="utf-8")
    return result
