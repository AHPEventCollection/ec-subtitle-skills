"""Independent audio correspondence inside operator-specified repeated phrases.

Runs in the existing SOFA profile. Optional local inference records proposals
separately. Neither the original SOFA run nor any user subtitle is overwritten.
"""
from __future__ import annotations

import itertools
import json
import os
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


def audio_signature(mv_dir, source):
    output = mv_dir / "review/structure"
    alignment = mv_dir / "review/alignment"
    files = [output/"source-events.tsv", output/"candidate-source.txt", output.parent/"phrases.tsv",
             mv_dir/"work/sofa-input/vocals.wav", mv_dir/"work/vocals.wav", alignment/"sofa-line-phones.json", alignment/"raw-sofa-current.txt",
             alignment/"candidates/sofa-only.srt", alignment/"text-only.tsv",
             mv_dir/"work/sofa-input/htk/words/vocals.lab", output/"audio-pairs.tsv", output/"audio-input.tsv",
             output/"edge-input.json", output/"edge-review.tsv", output/"audio-correspondence.txt"]
    signature = {str(p.relative_to(mv_dir)):fingerprint(p) if p.is_file() else None for p in files}
    artifacts = [source]
    if os.environ.get("SUBTITLE_RUNTIME_SOFA_MODEL") and os.environ.get("SUBTITLE_RUNTIME_SOFA_TOOL"):
        artifacts += [Path(os.environ["SUBTITLE_RUNTIME_SOFA_MODEL"]),
                      Path(os.environ["SUBTITLE_RUNTIME_SOFA_TOOL"])/"onnx_infer.py"]
    for p in artifacts:
        stat = p.stat()
        signature[str(p.resolve())] = [stat.st_size,stat.st_mtime_ns]
    for filename in ("phrase_audio.py","audio_consensus.py","vocal_refine.py","phrase_discovery.py","phrase_structure.py"):
        signature[filename] = fingerprint(Path(__file__).with_name(filename))
    return signature


def analyze_phrase_audio(mv_dir: Path) -> Path:

    output = mv_dir / "review" / "structure"
    plan = mv_dir / "review" / "phrases.tsv"
    events = normalized_events(read_tsv(output / "source-events.tsv"))
    source = find_source_video(mv_dir)
    duration = probe_media(source).duration
    rows = load_phrases(plan, events, duration)
    marker = output/"analysis-cache.json"
    if marker.is_file() and (output/"audio-correspondence.txt").is_file():
        try:
            cached = json.loads(marker.read_text(encoding="utf-8"))
        except ValueError:
            cached = None
        if cached == audio_signature(mv_dir, source):
            return output/"audio-correspondence.txt"
    import librosa
    import numpy as np
    ffmpeg = resolve_binary("ffmpeg")
    pair_rows, report = [], ["重复乐句音频对应", "比较原声与独立人声的局部频谱位移，证据不足时核对色度和MFCC路径，保留候选与未听校状态", ""]
    sr, hop_length = 16000, 800
    with tempfile.TemporaryDirectory(prefix="mv-phrase-audio-") as temporary:
        wav = Path(temporary) / "source.wav"
        subprocess.run([str(ffmpeg), "-v", "error", "-nostdin", "-y", "-copyts", "-start_at_zero", "-i", str(source), "-map", "0:a:0",
                        "-vn", "-ac", "1", "-af", f"aresample={sr}:async=1:first_pts=0",
                        "-ar", str(sr), "-c:a", "pcm_s16le", str(wav)], check=True)
        y, _ = librosa.load(str(wav), sr=sr, mono=True)
        cache = {}
        vocal_file = mv_dir / "work/vocals.wav"
        signals = None
        by_id = {e["id"]: e for e in events}
        if vocal_file.is_file() and (output/"candidate-source.txt").is_file() and (
                Path((output/"candidate-source.txt").read_text(encoding="utf-8").strip()).resolve()
                == (mv_dir/"review/alignment/candidates/sofa-only.srt").resolve()):
            from audio_consensus import features, estimate
            vocal, _ = librosa.load(str(vocal_file), sr=sr, mono=True)
            if len(vocal) >= sr and abs(len(y)-len(vocal)) < sr*.25:
                mix_spec, _ = features(y,sr)
                vocal_spec, vocal_db = features(vocal,sr)
                signals = mix_spec, vocal_spec
        def fallback(row):
            key = row["group"],row["occurrence"]
            if key in cache:
                return cache[key]
            clip = y[round(row["start"]*sr):round(row["end"]*sr)]
            if len(clip) < 2048 or float(np.sqrt(np.mean(clip*clip))) < 1e-6:
                report.append(f"{row['label']}音频过短或近乎静音，保留局部核对")
                return None
            chroma = librosa.feature.chroma_stft(y=clip, sr=sr, n_fft=2048, hop_length=hop_length)
            mfcc = librosa.feature.mfcc(y=clip, sr=sr, n_mfcc=13, n_fft=2048, hop_length=hop_length)[1:]
            cache[key] = (chroma,mfcc)
            return cache[key]

        for name, occurrences in group_rows(rows).items():
            for left, right in itertools.combinations(occurrences, 2):
                if not left["evidence"] or not right["evidence"]:
                    continue
                shift = estimate(left,right,by_id,*signals) if signals else None
                if shift:
                    a, b, evidence = shift
                    pair_rows.append(dict(group=name, source=left["occurrence"], target=right["occurrence"],
                        source_points="|".join(f"{v:.6f}" for v in a),
                        target_points="|".join(f"{v:.6f}" for v in b),
                        mean_cost="", resolution_seconds="0.010", quality="reliable",
                        quality_method="dual-spectrum-v1", quality_evidence=evidence))
                    report.append(f"{left['label']} ↔ {right['label']}，{evidence}")
                    continue
                left_features,right_features = fallback(left),fallback(right)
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
    if signals:
        from vocal_refine import refine
        refine(mv_dir, events, rows, pair_rows, vocal_db, vocal_spec)
    elif (output/"edge-review.tsv").exists():
        raise ValueError("分离人声缺失或时长不匹配，旧复核记录不可复用")
    result = output / "audio-correspondence.txt"
    result.write_text("\n".join(report)+"\n", encoding="utf-8")
    marker.write_text(json.dumps(audio_signature(mv_dir,source)),encoding="utf-8")
    return result
