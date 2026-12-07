"""Persist audio fingerprints at material extraction and reuse them after editing.

Only locates the same recording. It never projects LRC times into sung subtitles.
Uses the existing NumPy/FFmpeg runtime; no additional models are required.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
import re
import unicodedata

import numpy as np

SCHEMA = "ec.audio-material.v1"
RATE, HOP, FRAME, BANDS = 8000, 400, 1024, 32
STEP = HOP / RATE


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".pending")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(pending, path)


def decode(path, ffmpeg):
    result = subprocess.run(
        [str(ffmpeg), "-v", "error", "-i", str(path), "-map", "0:a:0",
         "-vn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"],
        check=True, capture_output=True)
    audio = np.frombuffer(result.stdout, dtype="<f4")
    if len(audio) < FRAME or not np.isfinite(audio).all():
        raise ValueError(f"Audio is empty, too short or invalid: {path}")
    return audio


def fingerprint(audio):
    frames = np.lib.stride_tricks.sliding_window_view(audio, FRAME)[::HOP]
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(FRAME), axis=1)) ** 2
    edges = np.unique(np.geomspace(3, FRAME // 2 + 1, BANDS + 1).astype(int))
    # Linear interpolation keeps a stable dimension even in the low bands.
    bands = np.stack([spectrum[:, a:b].mean(axis=1) for a, b in zip(edges, edges[1:])], axis=1)
    features = np.log1p(bands * 10000)
    features -= features.mean(axis=1, keepdims=True)
    norm = np.linalg.norm(features, axis=1, keepdims=True)
    features /= np.maximum(norm, 1e-9)
    features[np.mean(frames ** 2, axis=1) < 1e-8] = 0
    return features.astype(np.float32)


def record_material(media, record_dir, ffmpeg, *, title="", song_id=None, provenance=None, evidence=()):
    media, record_dir = Path(media).resolve(), Path(record_dir).resolve()
    before = sha256(media)
    existing = record_dir / "record.json"
    if existing.exists():
        old = read_json(existing)
        cache = record_dir / "fingerprint.npz"
        if old["media_sha256"] != before:
            raise ValueError("Record belongs to different media; choose a new record directory")
        if not cache.is_file() or sha256(cache) != old["fingerprint_sha256"]:
            raise ValueError("Existing fingerprint is damaged; retain evidence and create a new record")
        if (title and title != old.get("title")) or (song_id and song_id != old.get("song_id")):
            raise ValueError("Record identity differs; retain the old record and use a new directory")
        old["evidence"] = retain_evidence(record_dir, provenance, evidence, old.get("evidence", []))
        write_json(existing, old)
        return existing
    audio = decode(media, ffmpeg)
    features = fingerprint(audio)
    if sha256(media) != before:
        raise ValueError("Media changed while recording its fingerprint")
    record_dir.mkdir(parents=True, exist_ok=True)
    fp = record_dir / "fingerprint.npz"
    with fp.with_suffix(".pending").open("wb") as stream:
        np.savez_compressed(stream, features=features, duration=len(audio) / RATE)
    os.replace(fp.with_suffix(".pending"), fp)
    retained = retain_evidence(record_dir, provenance, evidence)
    write_json(existing, {
        "schema": SCHEMA, "media": str(media), "media_sha256": before,
        "title": title, "song_id": song_id, "duration": len(audio) / RATE,
        "step": STEP, "fingerprint": fp.name, "fingerprint_sha256": sha256(fp),
        "evidence": retained,
        "evidence_clock": "as_recorded_in_source_evidence; no_automatic_lyric_time_projection",
    })
    return existing


def retain_evidence(record_dir, provenance, evidence, retained=()):
    retained = list(retained)
    known = {r["sha256"] for r in retained}
    for item in ([provenance] if provenance else []) + list(evidence):
        source = Path(item)
        digest = sha256(source)
        if digest in known:
            continue
        target = record_dir / "evidence" / f"{digest[:12]}-{source.name}"
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(source, target)
        if sha256(target) != digest:
            raise ValueError("Source evidence changed while being retained")
        retained.append({"file": target.relative_to(record_dir).as_posix(), "sha256": digest})
        known.add(digest)
    return retained


def load_records(root):
    root = Path(root)
    records = []
    catalog_entries = {}
    for directory in [root, *list(root.parents)[:3]]:
        catalog_file = directory / "catalog.json"
        if catalog_file.is_file():
            catalog = read_json(catalog_file)
            if catalog.get("schema") == "ec.mv-audio-index.v1":
                for entry in catalog["entries"]:
                    record_path = directory / entry["record_rel"] if entry.get("record_rel") else Path(entry["record_path"])
                    catalog_entries[str(record_path.resolve())] = entry
                break
    paths = [root] if root.is_file() else sorted(root.rglob("record.json"))
    for path in paths:
        meta = read_json(path)
        if meta.get("schema") != SCHEMA or meta.get("step") != STEP:
            raise ValueError(f"Unsupported material record: {path}")
        fp = path.parent / meta["fingerprint"]
        if sha256(fp) != meta["fingerprint_sha256"]:
            raise ValueError(f"Fingerprint identity mismatch: {fp}")
        with np.load(fp, allow_pickle=False) as value:
            features = value["features"].copy()
        record = {"meta": meta, "path": str(path.resolve()), "features": features}
        if str(path.resolve()) in catalog_entries:
            entry = catalog_entries[str(path.resolve())]
            if entry["media_sha256"] == meta["media_sha256"]:
                record["catalog"] = entry
        records.append(record)
    if not records:
        raise ValueError("No audio material records found")
    return records


def correlations(source, query):
    if len(source) < len(query):
        return np.empty(0)
    size = 1 << (len(source) + len(query) - 2).bit_length()
    result = np.fft.irfft(
        (np.fft.rfft(source, size, axis=0) *
         np.conj(np.fft.rfft(query, size, axis=0))).sum(axis=1), size)
    return result[:len(source) - len(query) + 1] / len(query)


def normalized_title(title):
    """Remove presentation labels only; live/remix/re-recording remain distinct."""
    value = unicodedata.normalize("NFKC", title).casefold().strip()
    return re.sub(r"\s+(?:mv|music video|official audio|audio)(?:\s+version)?$", "", value).strip()


def same_song_candidates(candidates, records, threshold=0.83, margin=0.035):
    """Order tied archives without resolving different songs or repeated spans."""
    tied = [c for c in candidates if c["score"] >= threshold
            and candidates[0]["score"] - c["score"] < margin]
    if len(tied) < 2:
        return candidates[:1]
    identities, seen = set(), set()
    for candidate in tied:
        index = candidate["record"]
        entry = records[index].get("catalog", {})
        if index in seen or not entry.get("artist") or not entry.get("title"):
            return []
        seen.add(index)
        identities.add((unicodedata.normalize("NFKC", entry["artist"]).casefold().strip(),
                        normalized_title(entry["title"])))
    if len(identities) != 1:
        return []
    def priority(candidate):
        entry = records[candidate["record"]]["catalog"]
        return (entry.get("timing", {}).get("source") in {"sofa", "official_measured", "human_reviewed"},
                entry.get("reusable_subtitle") is True,
                {"final_ass": 3, "final_srt": 2, "eng_master": 1}.get(entry.get("subtitle_status"), 0),
                entry.get("date", ""), candidate["score"])
    return sorted(tied, key=priority, reverse=True)


def prefer_same_song(candidates, records, threshold=0.83, margin=0.035):
    ordered = same_song_candidates(candidates, records, threshold, margin)
    return ordered[0] if ordered else None


def decode_window(path, ffmpeg, start, duration, rate=RATE):
    if not Path(path).is_file():
        raise ValueError(f"Source media unavailable: {path}")
    result = subprocess.run([str(ffmpeg), "-v", "error", "-ss", f"{start:.6f}",
                             "-i", str(path), "-t", f"{duration:.6f}", "-map", "0:a:0",
                             "-vn", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"],
                            check=True, capture_output=True)
    audio = np.frombuffer(result.stdout, dtype="<f4").astype(np.float64)
    if not len(audio) or not np.isfinite(audio).all():
        raise ValueError("Empty or invalid decoded window")
    return audio


def fine_correlate(source, query, rate=RATE):
    """Normalized, mean-free time-domain correlation at sample precision."""
    source, query = np.asarray(source, dtype=float), np.asarray(query, dtype=float)
    n = len(query)
    if n < rate or len(source) < n or not np.isfinite(source).all() or not np.isfinite(query).all():
        raise ValueError("Insufficient waveform for fine correlation")
    query = query - query.mean()
    energy = float(query @ query)
    if energy < 1e-10:
        raise ValueError("Silent fine-correlation query")
    size = 1 << (len(source) + n - 2).bit_length()
    numerator = np.fft.irfft(np.fft.rfft(source, size) * np.conj(np.fft.rfft(query, size)), size)
    sums = np.r_[0., np.cumsum(source)]
    squares = np.r_[0., np.cumsum(source * source)]
    variance = squares[n:] - squares[:-n] - (sums[n:] - sums[:-n]) ** 2 / n
    scores = numerator[:len(variance)] / np.sqrt(np.maximum(variance * energy, 1e-20))
    peak = int(np.argmax(np.abs(scores)))
    return peak / rate, float(abs(scores[peak]))


def refine_window(media, record, match, ffmpeg, *, radius=0.12, threshold=0.65, max_spread=0.025):
    """Verify three raw waveform anchors; never promote a 50ms estimate to a fine axis."""
    if match.get("status") != "matched":
        return {**match, "status": "fallback_to_sofa", "reason": match.get("reason", match.get("status"))}
    source = Path(record["meta"]["media"])
    try:
        if sha256(source) != record["meta"]["media_sha256"]:
            raise ValueError("Source media hash changed")
        start, end = match["start"], match["end"]
        length = min(3.0, (end - start) / 3)
        coarse = match["export_to_source_offset"]
        anchors = []
        for position in np.linspace(start + 0.12, end - length - 0.12, 3):
            reference_start = max(0., position + coarse - radius)
            query = decode_window(media, ffmpeg, position, length)
            reference = decode_window(source, ffmpeg, reference_start, length + 2 * radius)
            lag, score = fine_correlate(reference, query)
            offset = reference_start + lag - position
            anchors.append({"export_start": float(position), "refined_offset": offset, "fine_score": score})
        offsets = [a["refined_offset"] for a in anchors]
        score = min(a["fine_score"] for a in anchors)
        spread = max(offsets) - min(offsets)
        result = {**match, "fine_anchors": anchors, "fine_score": score, "fine_offset_spread": spread}
        if score < threshold or spread > max_spread or any(abs(x - coarse) > radius for x in offsets):
            return {**result, "status": "fallback_to_sofa", "reason": "jump_speed_or_recording_mismatch"}
        offset = round(float(np.median(offsets)), 3)
        if start + offset < -0.015 or end + offset > record["meta"]["duration"] + 0.015:
            return {**result, "status": "fallback_to_sofa", "reason": "fine_window_outside_source"}
        return {**result, "refined_offset": offset, "source_start": round(start + offset, 3),
                "source_end": round(end + offset, 3)}
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        return {**match, "status": "fallback_to_sofa", "reason": "fine_decode_failed", "error": str(exc)}


def match_probe(query, records, *, threshold=0.83, margin=0.035):
    if len(query) < 20 or np.count_nonzero(np.linalg.norm(query, axis=1) > 0.5) < len(query) * 0.8:
        return {"status": "unmatched", "reason": "short_or_silent"}
    candidates = []
    for index, record in enumerate(records):
        scores = correlations(record["features"], query)
        for _ in range(2):
            if not len(scores):
                break
            peak = int(np.argmax(scores))
            score = float(scores[peak])
            if not math.isfinite(score):
                break
            candidates.append({"record": index, "source_start": round(peak * STEP, 3), "score": score})
            scores[max(0, peak - 20):peak + 21] = -np.inf
    candidates.sort(key=lambda row: row["score"], reverse=True)
    if not candidates or candidates[0]["score"] < threshold:
        return {"status": "unmatched", "candidates": candidates[:2]}
    selected = prefer_same_song(candidates, records, threshold, margin)
    if selected is None:
        return {"status": "ambiguous", "candidates": candidates}
    return {"status": "matched", **selected, "runner_up": [c for c in candidates if c is not selected]}


def locate_windows(features, duration, records, windows=None):
    """Three ordered interior anchors verify a supplied window without re-ASR."""
    output = []
    if windows is None:
        starts = list(np.arange(0, max(0.01, duration - 6), 3))
        starts.append(max(0, duration - 6))
        windows = [{"start": float(s), "end": min(duration, float(s) + 6)} for s in sorted(set(starts))]
    for window in windows:
        start, end = float(window["start"]), float(window["end"])
        if not 0 <= start < end <= duration + 0.1:
            raise ValueError("Matching window is outside exported audio")
        size = min(6.0, (end - start) * 0.6)
        if size < 2:
            output.append({**window, "status": "unmatched", "reason": "window_too_short"})
            continue
        anchors = []
        for offset in np.linspace(start + 0.1, max(start + 0.1, end - size - 0.1), 3):
            frame = round(offset / STEP)
            query = features[frame:frame + round(size / STEP)]
            result = match_probe(query, records)
            anchors.append({"export_start": round(frame * STEP, 3), **result})
        # Resolve a locally repeated phrase only when all three ordered anchors
        # support one common source offset. A complete repeated span stays ambiguous.
        options = []
        for anchor in anchors:
            if anchor["status"] == "matched":
                options.append([anchor, *anchor.get("runner_up", [])])
            else:
                options.append(anchor.get("candidates", []))
        paths = []
        for hypothesis in options[0]:
            shift = hypothesis["source_start"] - anchors[0]["export_start"]
            chosen = []
            for anchor, candidates in zip(anchors, options):
                valid = [c for c in candidates if c["record"] == hypothesis["record"] and c["score"] >= 0.83
                         and abs(c["source_start"] - anchor["export_start"] - shift) <= 0.15]
                if valid:
                    chosen.append({**max(valid, key=lambda c: c["score"]), "export_start": anchor["export_start"]})
            if len(chosen) == 3:
                paths.append(chosen)
        paths.sort(key=lambda path: sum(c["score"] for c in path), reverse=True)
        ranked = [{"record": p[0]["record"], "score": sum(c["score"] for c in p) / 3,
                   "path": p} for p in paths]
        alternatives = same_song_candidates(ranked, records) if ranked else []
        selected = alternatives[0] if alternatives else None
        consistent = selected is not None
        row = {**window, "status": "matched" if consistent else "needs_probe", "anchors": anchors}
        alternate_rows = []
        # Each archive has its own source clock; keep its independently supported
        # three-anchor offset for downstream waveform and subtitle checks.
        for alternative in alternatives[1:]:
            good = alternative["path"]
            record = records[good[0]["record"]]
            offset = float(np.median([a["source_start"] - a["export_start"] for a in good]))
            if start + offset >= -0.1 and end + offset <= record["meta"]["duration"] + 0.1:
                alternate_rows.append({**window, "status": "matched", "anchors": good,
                    "material_record": record["path"], "matched_title": record["meta"]["title"],
                    "matched_song_id": record["meta"].get("song_id"),
                    "source_start": round(start + offset, 3), "source_end": round(end + offset, 3),
                    "export_to_source_offset": round(offset, 3),
                    "score": round(min(a["score"] for a in good), 4)})
        if consistent:
            good = selected["path"]
            offsets = [a["source_start"] - a["export_start"] for a in good]
            record = records[good[0]["record"]]
            offset = float(np.median(offsets))
            source_start, source_end = start + offset, end + offset
            if source_start < -0.1 or source_end > record["meta"]["duration"] + 0.1:
                row.update(status="needs_probe", reason="mapped_window_outside_material")
            else:
                row.update(material_record=record["path"], matched_title=record["meta"]["title"],
                           matched_song_id=record["meta"]["song_id"], source_start=round(source_start, 3),
                           source_end=round(source_end, 3), export_to_source_offset=round(offset, 3),
                           score=round(min(a["score"] for a in good), 4))
                expected_id, matched_id = window.get("song_id"), record["meta"].get("song_id")
                expected_title, matched_title = window.get("title"), record["meta"].get("title")
                if (expected_id and matched_id and expected_id != matched_id) or (
                    not (expected_id and matched_id) and expected_title and matched_title
                    and expected_title.casefold().strip() != matched_title.casefold().strip()
                ):
                    row.update(status="identity_mismatch", reason="review_expected_and_matched_identity")
        output.append(row)
        if alternate_rows:
            row["same_song_alternatives"] = alternate_rows
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    sub = parser.add_subparsers(dest="command", required=True)
    record = sub.add_parser("record")
    record.add_argument("--media", required=True, type=Path)
    record.add_argument("--record-dir", required=True, type=Path)
    record.add_argument("--title", default="")
    record.add_argument("--song-id", type=int)
    record.add_argument("--provenance-json", type=Path)
    record.add_argument("--evidence", type=Path, action="append", default=[])
    match = sub.add_parser("match")
    match.add_argument("--media", required=True, type=Path)
    match.add_argument("--records-root", required=True, type=Path)
    match.add_argument("--windows-json", type=Path)
    match.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    started = time.monotonic()
    if args.command == "record":
        print(record_material(args.media, args.record_dir, args.ffmpeg, title=args.title,
                              song_id=args.song_id, provenance=args.provenance_json, evidence=args.evidence))
        return 0
    (args.out_dir / "song_segments.matched.json").unlink(missing_ok=True)
    media_identity = sha256(args.media)
    audio = decode(args.media, args.ffmpeg)
    records = load_records(args.records_root)
    payload = read_json(args.windows_json) if args.windows_json else None
    windows = payload.get("segments", []) if isinstance(payload, dict) else payload
    if args.windows_json and not windows:
        raise ValueError("Supplied windows are empty")
    matches = locate_windows(fingerprint(audio), len(audio) / RATE, records, windows)
    unresolved = [{"start": r["start"], "end": r["end"]} for r in matches if r["status"] != "matched"]
    report = {"schema": "ec.audio-material-match.v1", "media": str(args.media.resolve()),
              "media_sha256": media_identity, "duration": len(audio) / RATE,
              "matches": matches, "probe_ranges": unresolved, "elapsed_seconds": time.monotonic() - started,
              "status": "needs_probe" if unresolved else "matched",
              "scope": "recording_and_window_mapping_only; validate_lyrics_then_run_sofa"}
    if sha256(args.media) != media_identity:
        raise ValueError("Export audio changed during matching")
    write_json(args.out_dir / "material-match.json", report)
    # Only carry forward explicit input windows; never invent exact cuts from probe spacing.
    if windows and not unresolved and all("order" in r or "song_order" in r for r in matches):
        for row in matches:
            if row.get("subtitle_file") and not Path(row["subtitle_file"]).is_absolute():
                row["subtitle_file"] = str((args.windows_json.parent / row["subtitle_file"]).resolve())
        write_json(args.out_dir / "song_segments.matched.json",
                   {**(payload if isinstance(payload, dict) else {}),
                    "media": str(args.media.resolve()), "segments": matches})
    print(f"matched={len(matches) - len(unresolved)} needs_probe={len(unresolved)} "
          f"elapsed={report['elapsed_seconds']:.2f}s output={args.out_dir}")
    return 0 if not unresolved else 2


if __name__ == "__main__":
    raise SystemExit(main())
