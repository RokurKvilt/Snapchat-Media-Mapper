"""Compare raw Snapchat ZIP timestamps with messages, without extracting any files."""

import json
import re
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from statistics import median
from zipfile import ZipFile

from splitter import CREATED_MS, HISTORY_FILES, get_mtime


def read_export(folder):
    """Read the two histories and deduplicate media by ZIP metadata only."""
    def part_number(path):
        match = re.search(r"-(\d+)$", path.stem)
        return int(match.group(1)) if match else -1

    archives = sorted(p for p in folder.rglob("*") if p.suffix.lower() == ".zip" and p.is_file())
    histories = {}
    files = set()
    for path in sorted(archives, key=part_number):
        with ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                *parents, name = info.filename.split("/")
                if "chat_media" in parents:
                    if "thumbnail" in name.lower() or "_overlay~" in name:
                        continue
                    if "_media~" in name or re.search(r"_b~.+\.\w+$", name):
                        files.add((name, get_mtime(info), info.file_size, info.CRC))
                elif name in HISTORY_FILES and (not parents or parents[-1] == "json"):
                    histories[name] = json.loads(archive.read(info))

    times = sorted(
        msg[CREATED_MS]
        for history in histories.values()
        for messages in history.values()
        for msg in messages
        if isinstance(msg.get(CREATED_MS), (int, float))
    )
    if not times or not files:
        raise SystemExit("Need both message timestamps and eligible media in input ZIPs.")
    return times, [seconds * 1000 for _, seconds, _, _ in files]


def nearest_gap(times, timestamp):
    """Absolute gap in ms, with no matching penalty, date filter or time limit."""
    i = bisect_left(times, timestamp)
    neighbors = times[max(0, i - 1):i + 1]
    return min(abs(t - timestamp) for t in neighbors)


def check_assignments(out, times):
    """Report existing assignments separately so they cannot bias the raw test."""
    paths = [out / "json" / name for name in HISTORY_FILES]
    if not all(path.is_file() for path in paths):
        return

    gaps = []
    nearest = missing = 0
    for path in paths:
        for messages in json.loads(path.read_bytes()).values():
            for msg in messages:
                for attachment in msg.get("matched_media", []):
                    file = out / "chat_media" / Path(attachment["filename"]).name
                    if not file.is_file():
                        missing += 1
                        continue
                    timestamp = int(file.stat().st_mtime * 1000)
                    gap = abs(msg[CREATED_MS] - timestamp)
                    gaps.append(gap)
                    nearest += gap == nearest_gap(times, timestamp)

    print(f"Existing output: {len(gaps):,} attachments checked, {missing:,} missing files")
    if gaps:
        print(f"Assigned to a nearest message: {nearest:,}/{len(gaps):,}")
        print(f"Assigned gap: median {median(gaps):,} ms, maximum {max(gaps):,} ms")


def main():
    times, media = read_export(Path("input"))
    seconds = Counter(t // 1000 for t in times)
    counts = [seconds[t // 1000] for t in media]
    gaps = [nearest_gap(times, t) for t in media]
    print(f"Raw ZIPs: {len(times):,} messages, {len(media):,} eligible media files")
    print(f"Nearest gap: median {median(gaps):,} ms, maximum {max(gaps):,} ms")
    print(f"Under 1 second: {sum(g < 1000 for g in gaps):,}/{len(gaps):,}")
    print(f"Same UTC second: {sum(n > 0 for n in counts):,}/{len(counts):,}")
    print(f"One message in that second: {counts.count(1):,}")
    print(f"Multiple messages in that second: {sum(n > 1 for n in counts):,}")
    shifted = sum(nearest_gap(times, t + 60_000) < 1000 for t in media)
    print(f"Under 1 second after shifting media by +60 s: {shifted:,}/{len(media):,}")
    check_assignments(Path("output"), times)


if __name__ == "__main__":
    main()
