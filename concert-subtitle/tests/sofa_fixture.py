"""Synthetic SOFA evidence for unit tests ONLY, not a production receipt creator."""
from pathlib import Path

from common import file_sha256, load_events, package_input_hash, read_json, write_json
from song_sofa import LEGACY_SCHEMA, artifact, singing


def seed_sofa(section, start=None, end=None):
    section = Path(section)
    events = load_events(section / "events.json")
    for i, e in enumerate(events):
        e.setdefault("id", f"line_{i}")
    original = read_json(section / "events.json")
    write_json(section / "events.json", {**original, "events": events} if isinstance(original, dict) else events)
    if (section / "input.json").exists():
        package = read_json(section / "input.json")
    else:
        package = {"section_id": section.name, "section_type": "song", "audio_path": "audio.flac",
                   "lyrics_file": "lyrics.txt", "section_start": start, "section_end": end}
        (section / "lyrics.txt").write_text("\n".join(e["source_text"] for e in singing(events)), encoding="utf-8")
    package["input_hash"] = package_input_hash(package)
    write_json(section / "input.json", package)
    if not (section / package["audio_path"]).exists():
        (section / package["audio_path"]).write_bytes(b"synthetic-audio-fixture")
    base = section / "evidence/sofa/test"
    base.mkdir(parents=True, exist_ok=True)
    rows = [{"id": e["id"], "source_text": e["source_text"], "phones": ["a"]} for e in singing(events)]
    write_json(base / "plan.json", {"input_hash": package["input_hash"], "lines": rows})
    (base / "vocals.lab").write_text("SP " + " SP ".join("a" for _ in rows) + " SP\n")
    aligned = [{k: e[k] for k in ("id", "source_text", "start", "end")} for e in singing(events)]
    (base / "htk.lab").write_text("\n".join(f"{round(e['start'] * 10000000)} {round(e['end'] * 10000000)} a" for e in aligned))
    write_json(base / "aligned.json", aligned)
    commands = {"separation_run": ["fixture-separation"], "sofa_run": ["fixture-sofa"]}
    files = {"audio": artifact(section / package["audio_path"], section),
             "lyrics": artifact(section / package["lyrics_file"], section)}
    for key, cmd in commands.items():
        path = base / f"{key}.json"
        write_json(path, {"status": "completed", "returncode": 0, "command": cmd})
        files[key] = artifact(path, section)
    for key, name in {"plan": "plan.json", "lab": "vocals.lab", "htk": "htk.lab", "aligned": "aligned.json"}.items():
        files[key] = artifact(base / name, section)
    for key in ("mix", "vocals", "sofa_audio"):
        files[key] = artifact(section / package["audio_path"], section)
    receipt = base / "receipt.json"
    write_json(receipt, {"schema": LEGACY_SCHEMA, "input_hash": package["input_hash"],
                         "commands": commands, "files": files})
    path = section / "report.json"
    report = read_json(path) if path.exists() else {}
    report["sofa_alignment"] = {"path": receipt.relative_to(section).as_posix(), "sha256": file_sha256(receipt)}
    write_json(path, report)
    return receipt
