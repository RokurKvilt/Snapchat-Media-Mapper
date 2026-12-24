"""Extract Snapchat archives and attach local media references to the two histories."""

import bisect
import calendar
import json
import logging
import os
import re
import shutil
import struct
import sys
import zipfile
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from tqdm import tqdm
from tqdm.contrib.logging import logging_redirect_tqdm

HISTORY_FILES = ("chat_history.json", "snap_history.json")
CREATED_MS = "Created(microseconds)"  # The export stores Unix milliseconds despite the label.
PHASE_NAMES = ["Extracting ZIPs", "Matching media", "Writing histories"]
TIMESTAMP_MATCH_THRESHOLD = 30_000  # max ms proximity for timestamp matching
MEDIA_PENALTY = 5_000               # penalty per existing match to spread media
LOGGER = logging.getLogger(__name__)


@dataclass
class Report:
    archives: int = 0
    duplicates: int = 0
    renamed: int = 0
    json_files: int = 0
    memory_files: int = 0
    chat_files: int = 0
    candidates: int = 0
    matched: int = 0
    overlays: int = 0
    overlays_used: int = 0


class Progress:
    """Show a separate total for each phase, only in interactive terminals."""
    def __init__(self, phases=PHASE_NAMES):
        self._phases = phases
        self._phase = 0
        self._bar = None

    def phase(self, total):
        self.close()
        self._phase += 1
        desc = self._phases[self._phase - 1]
        self._bar = tqdm(
            total=total, desc=f"[{self._phase}/{len(self._phases)}] {desc}",
            leave=False, disable=None, dynamic_ncols=True, colour="#00d4aa",
            bar_format="{desc}  {bar}  {n_fmt}/{total_fmt} [{elapsed}]",
        )

    def update(self, n=1):
        self._bar.update(n)

    def close(self):
        if self._bar is not None:
            self._bar.close()


def get_mtime(info):
    """Extract UTC mtime from ZipInfo central directory 0x5455 extra field."""
    extra = info.extra
    i = 0
    while i + 4 <= len(extra):
        tag, size = struct.unpack_from("<HH", extra, i)
        i += 4
        if tag == 0x5455 and size >= 5 and i + size <= len(extra) and extra[i] & 1:
            return struct.unpack_from("<I", extra, i + 1)[0]
        i += size
    return calendar.timegm(info.date_time + (0, 0, -1))


def _file_destination(zf, info, path, mtime):
    """Skip identical repeats and give distinct versions an unused filename."""
    dest = path
    number = 2
    while dest.exists():
        stat = dest.stat()
        if stat.st_size == info.file_size and stat.st_mtime == mtime:
            with zf.open(info) as incoming, dest.open("rb") as existing:
                while chunk := incoming.read(1024 * 1024):
                    if chunk != existing.read(len(chunk)):
                        break
                else:
                    return None
        dest = path.with_name(f"{path.stem} ({number}){path.suffix}")
        number += 1
    return dest


def _archive_path(member):
    """Map a ZIP member to its relative output path. Only chat media is flattened."""
    parts = member.split("/")
    folders = parts[:-1]
    if "chat_media" in folders:
        root, relative = "chat_media", parts[-1:]
    elif "memories" in folders:
        root = "memories"
        relative = parts[parts.index(root) + 1:]
    elif parts[-1].lower().endswith(".json"):
        root = "json"
        relative = parts[parts.index(root) + 1:] if root in folders else parts
    else:
        return None

    if any(part in ("", ".", "..") or "\\" in part or Path(part).drive for part in relative):
        sys.exit(f"Invalid {root} path: {member}")
    return Path(root, *relative)


def extract_zips(input_dir, stage, progress, report, existing=None):
    """Extract JSON files, flat chat media and the memories tree, retaining ZIP mtimes."""
    zips = sorted(p for p in input_dir.rglob("*") if p.suffix.lower() == ".zip" and p.is_file())
    if not zips:
        sys.exit("No ZIP files found. Place all parts of one Snapchat export in input/.")

    def part_number(path):
        match = re.search(r"-(\d+)$", path.stem)
        return int(match.group(1)) if match else -1

    skip = set()
    if existing is not None:
        skip.add("chat_media")
        memories = existing / "memories"
        if memories.is_dir() and any(memories.iterdir()):
            skip.add("memories")
    report.archives = len(zips)
    progress.phase(report.archives)
    for i, zf_path in enumerate(sorted(zips, key=part_number), 1):
        tqdm.write(f"Extracting ZIP {i}/{len(zips)}  {zf_path}")
        with zipfile.ZipFile(zf_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                path = _archive_path(info.filename)
                if path is None or path.parts[0] in skip:
                    continue
                if existing is not None and (existing / path).exists():
                    continue

                dest = stage / path
                mtime = get_mtime(info)
                if path.parent != Path("json") or path.name not in HISTORY_FILES:
                    dest = _file_destination(zf, info, dest, mtime)
                    if dest is None:
                        report.duplicates += 1
                        continue
                    if dest != stage / path:
                        report.renamed += 1

                if path.parts[0] != "chat_media":
                    dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.utime(dest, (mtime, mtime))
                if path.parts[0] == "memories":
                    report.memory_files += 1
        progress.update(1)


def load_history_json(json_dir, filename):
    """Load an optional Snapchat history file, returning an empty history if absent."""
    path = json_dir / filename
    if not path.exists():
        LOGGER.warning("%s was not found; continuing with an empty history.", path)
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        LOGGER.warning("Unable to load %s; continuing with an empty history: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        LOGGER.warning("%s did not contain a conversation object; continuing with an empty history.", path)
        return {}
    return data


def find_owner(chat_data, snap_data):
    """Identify account owner from first outgoing message."""
    for conv in chain(chat_data.values(), snap_data.values()):
        for m in conv:
            if m.get("IsSender"):
                return m.get("From", "unknown_user")
    return "unknown_user"


def _build_message_index(chat_data, snap_data):
    """Prepare original records and sort only references, preserving conversation tie order."""
    days = defaultdict(lambda: defaultdict(list))
    for history in (chat_data, snap_data):
        for conversation, messages in history.items():
            for message in messages:
                message.pop("Media IDs", None)
                message["matched_media"] = []
                if message.get("Created") and isinstance(message.get(CREATED_MS), (int, float)):
                    days[message["Created"][:10]][conversation].append(message)

    indexes = {}
    for day, conversations in days.items():
        messages = [m for group in conversations.values() for m in group]
        messages.sort(key=lambda m: m[CREATED_MS])
        indexes[day] = {
            "timestamps": [m[CREATED_MS] for m in messages],
            "messages": messages,
        }
    return indexes


def _closest_message(index, mtime_ms):
    """Return the closest indexed message to mtime_ms using binary search."""
    timestamps = index["timestamps"]
    if not timestamps:
        return None, float("inf"), float("inf")

    window_start = bisect.bisect_left(timestamps, mtime_ms - TIMESTAMP_MATCH_THRESHOLD)
    window_end = bisect.bisect_right(timestamps, mtime_ms + TIMESTAMP_MATCH_THRESHOLD)
    candidates = range(window_start, window_end)
    if window_start == window_end:
        pos = bisect.bisect_left(timestamps, mtime_ms)
        candidates = (pos - 1, pos)

    best, best_diff, best_real = None, float("inf"), float("inf")
    for candidate in candidates:
        if not 0 <= candidate < len(timestamps):
            continue
        message = index["messages"][candidate]
        real_diff = abs(timestamps[candidate] - mtime_ms)
        ranked_diff = real_diff + len(message["matched_media"]) * MEDIA_PENALTY
        if ranked_diff < best_diff:
            best, best_diff, best_real = message, ranked_diff, real_diff
    return best, best_diff, best_real


def match_media(indexes, media_dir, progress, report):
    """Scan media, pair overlays by mtime bucket, match all files to messages by timestamp."""
    media_files, overlay_files = [], []
    files = list(media_dir.iterdir())
    for f in files:
        if not f.is_file() or "thumbnail" in f.name.lower():
            continue
        if "_overlay~" in f.name:
            overlay_files.append(f)
        elif "_media~" in f.name or re.search(r"_b~.+\.\w+$", f.name):
            media_files.append(f)

    # Cycle overlays within each second, preserving directory order in both lists.
    overlay_pairs = {}
    mtime_buckets = defaultdict(lambda: [[], []])
    for f in media_files:
        if "_media~" in f.name:
            mtime_buckets[int(f.stat().st_mtime)][0].append(f)
    for f in overlay_files:
        mtime_buckets[int(f.stat().st_mtime)][1].append(f)
    for media, overlays in mtime_buckets.values():
        if overlays:
            for i, item in enumerate(media):
                overlay_pairs[item.name] = overlays[i % len(overlays)]

    report.chat_files = len(files)
    report.candidates = len(media_files)
    report.overlays = len(overlay_files)
    used_overlays = set()
    progress.phase(len(media_files))
    for f in media_files:
        try:
            media_day = date.fromisoformat(f.name[:10])
        except ValueError:
            LOGGER.warning("Skipping matching for a media file with an invalid date prefix: %s", f.name)
            progress.update(1)
            continue

        mtime_ms = int(f.stat().st_mtime * 1000)
        best, best_diff, best_real = None, float("inf"), float("inf")
        for offset in (0, -1, 1):
            target = str(media_day + timedelta(offset))
            candidate, ranked_diff, real_diff = _closest_message(
                indexes.get(target, {"timestamps": [], "messages": []}),
                mtime_ms,
            )
            if ranked_diff < best_diff:
                best, best_diff, best_real = candidate, ranked_diff, real_diff
        if best and best_real <= TIMESTAMP_MATCH_THRESHOLD:
            attachment = {"filename": f.name}
            if f.name in overlay_pairs:
                attachment["overlay"] = overlay_pairs[f.name].name
                used_overlays.add(attachment["overlay"])
            best["matched_media"].append(attachment)
            report.matched += 1
        progress.update(1)

    report.overlays_used = len(used_overlays)


def write_histories(json_dir, histories, progress):
    """Write both histories, retaining the original timestamp when present."""
    progress.phase(len(histories))
    for filename, history in histories.items():
        path = json_dir / filename
        mtime = path.stat().st_mtime if path.exists() else None
        with path.open("w", encoding="utf-8") as dest:
            json.dump(history, dest, indent=2, ensure_ascii=False)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        progress.update(1)


def _add_missing_files(stage, out):
    """Fill gaps in an existing export without replacing its processed histories."""
    added = 0
    json_root = out.resolve() / "json"
    for src in (stage / "json").rglob("*"):
        if not src.is_file():
            continue
        dest = out / src.relative_to(stage)
        if dest.exists() or dest.is_symlink():
            continue
        if not dest.resolve().is_relative_to(json_root):
            sys.exit(f"Refusing to write outside output/json: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dest)
        added += 1
    if (stage / "memories").exists():
        (stage / "memories").rename(out / "memories")
    return added


def print_report(report, elapsed, *, histories=None, dates=None, added=0):
    """Describe this run only. A rerun never recalculates existing matches."""
    def row(label, value):
        print(f"  {label:<22} {value}")

    status = "Export complete" if histories is not None else "Existing export checked"
    print(f"\n{status} in {elapsed:.1f}s")
    print("-" * 54)
    row("ZIPs processed", f"{report.archives:,}")
    if histories is None:
        row("JSON files added", f"{added:,}")
        row("Memories files added", f"{report.memory_files:,}")
        print("  Existing histories and media matches were left unchanged.")
    else:
        chat, snaps = (histories[name] for name in HISTORY_FILES)
        row("Account owner", find_owner(chat, snaps))
        row("Date range", f"{min(dates)} to {max(dates)}" if dates else "No dated messages")
        row("Conversations", f"{len(chat.keys() | snaps.keys()):,}")
        row("Chat messages", f"{sum(map(len, chat.values())):,}")
        row("Snaps", f"{sum(map(len, snaps.values())):,}")
        row("JSON files", f"{report.json_files:,}")
        row("Memories files", f"{report.memory_files:,}")

        print(f"\nChat media ({report.chat_files:,} files)")
        print("-" * 54)
        total = report.candidates
        if total:
            row("Matched media", f"{report.matched:,} / {total:,} ({report.matched / total:.1%})")
        else:
            row("Matched media", "No eligible files")
        row("Unmatched media", f"{total - report.matched:,}")
        row("Overlays used", f"{report.overlays_used:,} / {report.overlays:,}")
        row("Thumbnails and other", f"{report.chat_files - total - report.overlays:,}")

    if report.duplicates or report.renamed:
        print()
        row("Duplicates skipped", f"{report.duplicates:,}")
        row("Renamed to keep both", f"{report.renamed:,}")
    print("\nOutput folder: output/")


def main():
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    started = monotonic()
    report = Report()
    out = Path("output")
    existing_chat = (out / "chat_media").is_dir() and all(
        (out / "json" / name).is_file() for name in HISTORY_FILES
    )
    if not existing_chat:
        for name in ("json", "chat_media", "memories"):
            folder = out / name
            if folder.exists() and any(folder.iterdir()):
                sys.exit(f"{folder} is not empty. Move it aside before exporting.")

    phases = PHASE_NAMES[:1] if existing_chat else PHASE_NAMES
    staging = TemporaryDirectory(dir=".", prefix=".snapback-")
    with staging as tmp, logging_redirect_tqdm(), closing(Progress(phases)) as progress:
        stage = Path(tmp)
        json_dir, media_dir = stage / "json", stage / "chat_media"
        memories = stage / "memories"
        json_dir.mkdir()
        media_dir.mkdir()
        extract_zips(Path("input"), stage, progress, report, out if existing_chat else None)
        if existing_chat:
            added = _add_missing_files(stage, out)
            progress.close()
            print_report(report, monotonic() - started, added=added)
            return

        histories = {name: load_history_json(json_dir, name) for name in HISTORY_FILES}
        chat, snaps = histories["chat_history.json"], histories["snap_history.json"]
        indexes = _build_message_index(chat, snaps)
        match_media(indexes, media_dir, progress, report)
        write_histories(json_dir, histories, progress)
        report.json_files = sum(p.is_file() for p in json_dir.rglob("*"))

        out.mkdir(exist_ok=True)
        json_dir.rename(out / "json")
        media_dir.rename(out / "chat_media")
        if memories.exists():
            memories.rename(out / "memories")

    print_report(report, monotonic() - started, histories=histories, dates=indexes)


if __name__ == "__main__":
    try:
        main()
    except (zipfile.BadZipFile, OSError) as exc:
        sys.exit(f"Export failed: {exc}")
