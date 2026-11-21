"""Opt-in real runner smoke on an isolated excerpt; never writes to its source project."""
import argparse
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_review_clips import build_review_clips, build_source_preview  # noqa: E402
from common import (canonical_hash, file_sha256, manifest_section_contract,
                    package_input_hash, read_json, write_json)  # noqa: E402
from runtime_manager import choose_runtime_root, executable_path, load_json  # noqa: E402
from song_sofa import adopt, require_song_sofa, run_alignment  # noqa: E402
from validate_section import validate_section  # noqa: E402


def verify_outputs(out, ffmpeg, original_audio, source_hash):
    section = out / "run/sections/song_01"
    require_song_sofa(section)
    gate = validate_section(section)
    if gate["hard_failures"]:
        raise AssertionError(gate["hard_failures"])
    build_source_preview(out)
    result = build_review_clips(out, ffmpeg_value=ffmpeg)
    if file_sha256(original_audio) != source_hash:
        raise AssertionError("source audio changed")
    (out / "验证结果.txt").write_text(
        "真实音频节选已执行人声分离与SOFA，原始音素与交付时间回读一致\n"
        "漏跑SOFA时导出拒绝且未生成待检查文件；完整执行后逐段及整场候选导出通过\n"
        "源音频哈希未变，未修改制作工程；这是工具链验证，不是整场听校或人工批准\n"
        + str(result[0]["subtitle"]) + "\n", encoding="utf-8")
    print(out / "验证结果.txt")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--start", type=float, required=True)
    parser.add_argument("--end", type=float, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--project", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    if out.exists():
        raise FileExistsError(out)
    runtime, _ = choose_runtime_root(None, str(args.project))
    config = load_json(runtime / "runtime.json")
    ffmpeg = executable_path(runtime, config, "ffmpeg")
    source_hash = file_sha256(args.audio)
    rows = read_json(args.rows)[:2]
    duration = args.end - args.start
    section = out / "run/sections/song_01"
    section.mkdir(parents=True)
    write_json(out / ".subtitle-runtime.json", {"runtime_root": str(runtime)})
    audio = section / "audio.flac"
    subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-n", "-ss", str(args.start), "-i", str(args.audio),
                    "-t", str(duration), "-ac", "1", "-ar", "16000", str(audio)], check=True)
    source = out / "source.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i", "color=s=320x180:r=25",
                    "-i", str(audio), "-t", str(duration), "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
    lyrics = section / "lyrics.txt"
    lyrics.write_text("\n".join(r["ja"] for r in rows), encoding="utf-8")
    item = dict(id="song_01", type="song", order=1, start=0, end=duration, context_start=0,
                context_end=duration, title="smoke", artist="", boundary_source="excerpt", boundary_confidence=1.0)
    manifest = dict(schema_version="0.1.0", concert_id="sofa-smoke", source_media=str(source),
                    audio_path=str(audio), duration_seconds=duration, sections=[item])
    write_json(out / "run/concert_manifest.json", manifest)
    package = dict(concert_id="sofa-smoke", section_id="song_01", section_type="song", order=1,
                   title="smoke", artist="", section_start=0, section_end=duration, context_start=0,
                   context_end=duration, timeline_origin=0, audio_context_origin=0, audio_path="audio.flac",
                   lyrics_file="lyrics.txt", lyrics_hash=file_sha256(lyrics), boundary_source="excerpt",
                   boundary_confidence=1.0, review_priority="normal", gpu_required=True,
                   manifest_section_hash=canonical_hash(manifest_section_contract(manifest, 0)))
    package["input_hash"] = package_input_hash(package)
    write_json(section / "input.json", package)
    lines = [{"id": f"line_{i}", "source_text": r["ja"], "phones": r["phones"]} for i, r in enumerate(rows)]
    plan = section / "plan.json"
    write_json(plan, {"input_hash": package["input_hash"], "lines": lines})
    write_json(section / "events.json", {"events": [dict(id=r["id"], source_text=r["source_text"],
        translation=rows[i]["zh"], start=i, end=i + .5) for i, r in enumerate(lines)]})
    write_json(section / "report.json", {})
    try:
        build_source_preview(out)
    except ValueError:
        pass
    else:
        raise AssertionError("missing-SOFA delivery was not blocked")
    if (out / "待检查").exists():
        raise AssertionError("rejected delivery created output")
    receipt = run_alignment(section, plan)
    adopt(section, receipt)
    verify_outputs(out, ffmpeg, args.audio, source_hash)


if __name__ == "__main__":
    main()
