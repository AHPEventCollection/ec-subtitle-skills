"""Incremental, archive-external maintenance of ec.mv-audio-index.v1.

This file and audio_material.py are bundled in both independently installable Skills.
Archive files are read-only. Only _audio_index is mutated.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

import audio_material as am

SCHEMA = "ec.mv-audio-index.v1"
APPROVED = {"final_ass", "final_srt", "eng_master"}
MEDIA = {".mp4", ".mkv", ".webm", ".mov", ".wav", ".flac", ".m4a", ".mp3"}


def inside(path, root):
    path, root = Path(path).resolve(), Path(root).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Path escapes expected root: {path}")
    return path


def catalog_path(entry, field, root):
    relative = entry.get(field.replace("_path", "_rel"))
    path = root / relative if relative else Path(entry[field])
    return inside(path, root)


def read_catalog(root):
    path = Path(root) / "catalog.json"
    data = am.read_json(path) if path.exists() else {"schema": SCHEMA, "entries": []}
    if data.get("schema") != SCHEMA or not isinstance(data.get("entries"), list):
        raise ValueError("Unsupported MV catalog schema")
    names = [e["folder_name"] for e in data["entries"]]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate catalog folder identity")
    return data


def natural_key(path):
    return tuple((1, int(x)) if x.isdigit() else (0, x.casefold())
                 for x in re.split(r"(\d+)", path.name))


def version_stem(path):
    return re.sub(r"[._ -]v\d+(?:\.\d+)*", "", path.stem, flags=re.I).casefold()


def select_assets(folder, old, media=None, subtitle=None):
    if media:
        media = inside(media, folder)
    elif old.get("media_path"):
        media = catalog_path(old, "media_path", folder)
        stem = re.sub(r"[._ -]v\d+(?:\.\d+)*", "", media.stem, flags=re.I)
        versions = [p for p in folder.iterdir() if p.is_file() and p.suffix == media.suffix
                    and re.sub(r"[._ -]v\d+(?:\.\d+)*", "", p.stem, flags=re.I) == stem]
        if versions:
            media = max(versions, key=natural_key)
    else:
        files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in MEDIA
                 and not re.search(r"preview|预览|candidate|候选", p.name, re.I)]
        if not files:
            raise ValueError("No root deliverable media; specify --media explicitly")
        # Multiple independent media need an explicit choice, not size/mtime guessing.
        stems = {re.sub(r"[._ -]v\d+(?:\.\d+)*", "", p.stem, flags=re.I) for p in files}
        if len(stems) > 1:
            raise ValueError("Multiple media identities; specify --media")
        media = max(files, key=natural_key)
    if not media.is_file():
        raise ValueError(f"Selected media is missing: {media}")
    if subtitle:
        subtitle = inside(subtitle, folder)
        status = ("final_" + subtitle.suffix[1:].lower()) if subtitle.parent == folder else "eng_master"
    else:
        approved = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {".ass", ".srt"}
                    and not re.search(r"danmaku|弹幕|candidate|候选|preview|预览|旧版", p.name, re.I)]
        if approved:
            preferred = [p for p in approved if p.suffix.lower() == ".ass"] or approved
            if old.get("subtitle_rel"):
                prior = inside(folder / old["subtitle_rel"], folder)
                versions = [p for p in preferred if version_stem(p) == version_stem(prior)]
                if versions:
                    preferred = versions
            if len({version_stem(p) for p in preferred}) > 1:
                raise ValueError("Multiple authoritative subtitle identities; specify --subtitle")
            subtitle = max(preferred, key=natural_key)
            status = "final_" + subtitle.suffix[1:].lower()
        else:
            masters = sorted(p for p in folder.rglob("master.*") if p.suffix.lower() in {".ass", ".srt"})
            if len(masters) > 1:
                raise ValueError("Multiple engineering masters; specify --subtitle")
            subtitle = masters[0] if masters else None
            status = "eng_master" if masters else "none_or_danmaku_only"
            if not masters and any(p.suffix.lower() in {".ass", ".srt"} and
                                   re.search(r"candidate|候选", str(p), re.I) for p in folder.rglob("*")):
                status = "eng_candidate_only"
    if subtitle and (not subtitle.is_file() or subtitle.suffix.lower() not in {".ass", ".srt"}):
        raise ValueError("Selected subtitle must be an existing ASS or SRT")
    return media.resolve(), subtitle.resolve() if subtitle else None, status


def valid_record(path, digest):
    try:
        meta = am.read_json(path)
        return (meta["schema"] == am.SCHEMA and meta["step"] == am.STEP
                and meta["media_sha256"] == digest and bool(am.load_records(path)))
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        return False


def update_index(archive_root, mv_dir=None, ffmpeg="ffmpeg", *, media=None, subtitle=None,
                 artist=None, title=None, timing_source=None, timing_evidence=None):
    archive_root = Path(archive_root).resolve()
    root = archive_root / "_audio_index"
    root.mkdir(exist_ok=True)
    inside(root, archive_root)
    lock = root / ".update.lock"
    # Exclusive writer; do not silently remove a possibly active writer's lock.
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    try:
        return _update(archive_root, root, mv_dir, ffmpeg, media, subtitle, artist, title,
                       timing_source, timing_evidence)
    finally:
        lock.unlink()


def _update(archive_root, root, mv_dir, ffmpeg, media, subtitle, artist, title, timing_source, timing_evidence):
    catalog = read_catalog(root)
    entries = {e["folder_name"]: e for e in catalog["entries"]}
    if not mv_dir and any(x is not None for x in (media, subtitle, artist, title, timing_source, timing_evidence)):
        raise ValueError("Asset/identity/timing overrides require --mv-dir")
    folders = [inside(mv_dir, archive_root)] if mv_dir else sorted(
        p for p in archive_root.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))
    updated, skipped, errors = [], [], []
    for folder in folders:
        if folder.parent != archive_root or folder.name.startswith(("_", ".")):
            raise ValueError("MV directory must be a direct archive child, excluding the index")
        folder = inside(folder, archive_root)
        old = entries.get(folder.name, {})
        try:
            selected_media, selected_subtitle, status = select_assets(folder, old, media, subtitle)
            digest = am.sha256(selected_media)
            subtitle_hash = am.sha256(selected_subtitle) if selected_subtitle else None
            timing = None
            if timing_source or timing_evidence:
                if timing_source not in {"sofa", "official_measured", "human_reviewed"} or not timing_evidence or not selected_subtitle:
                    raise ValueError("Timing requires approved subtitle, a supported timing source and evidence file")
                evidence = Path(timing_evidence).resolve()
                evidence_root = folder if evidence.is_relative_to(folder) else inside(root / "evidence", root)
                evidence = inside(evidence, evidence_root)
                timing = {"source": timing_source, "evidence_rel": evidence.relative_to(evidence_root).as_posix(),
                          "evidence_sha256": am.sha256(evidence), "media_sha256": digest,
                          "subtitle_sha256": subtitle_hash}
                if evidence_root != folder:
                    timing["evidence_scope"] = "index"
            record_dir = inside(root / "records" / folder.name, root)
            record = record_dir / "record.json"
            unchanged = valid_record(record, digest)
            if not unchanged:
                # Build completely before swapping the pair; no writes in the MV directory.
                with tempfile.TemporaryDirectory(prefix=".index-stage-", dir=root) as stage:
                    stage = Path(stage)
                    fresh = stage / "fresh"
                    am.record_material(selected_media, fresh, ffmpeg,
                                       title=title or old.get("title") or folder.name)
                    backup = stage / "old"
                    record_dir.parent.mkdir(exist_ok=True)
                    if record_dir.exists():
                        os.replace(record_dir, backup)
                    try:
                        os.replace(fresh, record_dir)
                    except BaseException:
                        if backup.exists():
                            os.replace(backup, record_dir)
                        raise
                updated.append(folder.name)
            else:
                skipped.append(folder.name)
            meta = am.read_json(record)
            if meta["media"] != str(selected_media):
                meta["media"] = str(selected_media)
                am.write_json(record, meta)
            match = re.match(r"(\d{4}-\d{1,2}-\d{1,2})\s+(.+?)\s*[-－]\s*(.+)$", folder.name)
            entry = {**old, "folder_name": folder.name, "status": "indexed",
                     "date": old.get("date") or (match[1] if match else ""),
                     "artist": artist or old.get("artist") or (match[2] if match else ""),
                     "title": title or old.get("title") or (match[3] if match else folder.name),
                     "archive_dir": str(folder), "media_path": str(selected_media),
                     "media_rel": selected_media.relative_to(folder).as_posix(),
                     "media_source": "root_deliverable" if selected_media.parent == folder else "explicit",
                     "media_sha256": digest, "duration": meta["duration"],
                     "subtitle_path": str(selected_subtitle) if selected_subtitle else None,
                     "subtitle_rel": selected_subtitle.relative_to(folder).as_posix() if selected_subtitle else None,
                     "subtitle_status": status, "reusable_subtitle": status in APPROVED,
                     "record_path": str(record), "record_rel": record.relative_to(root).as_posix()}
            if (old.get("media_sha256") != digest or old.get("subtitle_sha256") != subtitle_hash):
                entry.pop("timing", None)
            entry["subtitle_sha256"] = subtitle_hash
            if timing:
                entry["timing"] = timing
            entries[folder.name] = entry
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
            errors.append({"folder_name": folder.name, "error": str(exc)})
    result = {**catalog, "schema": SCHEMA, "archive_root": str(archive_root),
              "records_root": str(root / "records"),
              "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
              "entries": sorted(entries.values(), key=lambda e: e["folder_name"]),
              "total_dirs": len([p for p in archive_root.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))]),
              "indexed_count": len(entries), "reusable_subtitle_count": sum(e["reusable_subtitle"] for e in entries.values()),
              "candidate_only_count": sum(e["subtitle_status"] == "eng_candidate_only" for e in entries.values()),
              "no_subtitle_count": sum(e["subtitle_status"] == "none_or_danmaku_only" for e in entries.values()),
              "error_count": len(errors), "errors": errors}
    am.write_json(root / "catalog.json", result)
    return {"updated": updated, "skipped": skipped, "errors": errors, "catalog": str(root / "catalog.json")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="For a new approved MV, pass --timing-source and --timing-evidence in this same update; omit both only when provenance is unverified.")
    parser.add_argument("command", choices=["update-mv-index"])
    parser.add_argument("--archive-root", required=True, type=Path)
    parser.add_argument("--mv-dir", type=Path, help="Omit for an incremental refresh of all archive children")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    for option in ("media", "subtitle", "timing-evidence"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--artist")
    parser.add_argument("--title")
    parser.add_argument("--timing-source", choices=["sofa", "official_measured", "human_reviewed"])
    args = vars(parser.parse_args(argv))
    args.pop("command")
    result = update_index(**args)
    import json
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
