"""Find Vearwu videos, extract review frames, and import reviewed builds."""

import argparse
import csv
import io
import json
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from common.files import write_atomic
from common.runlock import section

BUILDS = ENGINE / "data" / "builds.csv"
CHANNELS = ("349810138", "3546885736368623")
VIDEO_ID = re.compile(r"BV[A-Za-z0-9]{10}")
TRAINING = (
    "shooting", "passing", "dribbling", "dexterity", "lower_body",
    "aerial", "defending", "gk1", "gk2", "gk3",
)


def run(program, *args, capture=False):
    if not shutil.which(program):
        raise ValueError(f"Install {program} to use this command.")
    return subprocess.run(
        [program, *map(str, args)], check=True, text=True, capture_output=capture,
    ).stdout


def video_url(video):
    if VIDEO_ID.fullmatch(video):
        return f"https://www.bilibili.com/video/{video}/"
    if re.fullmatch(r"https://www\.bilibili\.com/video/BV[A-Za-z0-9]{10}/?(?:\?[^\s]*)?", video):
        return video
    raise ValueError("Use a Bilibili BV ID or full video URL. Use ?p=2 to select part 2.")


def discover(args):
    writer = csv.writer(sys.stdout)
    writer.writerow(("channel", "video_id", "title", "url"))
    failed = []
    for channel in args.channels or CHANNELS:
        try:
            result = run(
                "yt-dlp", "--ignore-config", "--no-warnings", "--flat-playlist",
                "--playlist-end", args.limit, "--socket-timeout", "30",
                "--retries", "0", "--extractor-retries", "0", "--dump-single-json",
                f"https://space.bilibili.com/{channel}/video", capture=True,
            )
        except subprocess.CalledProcessError as exc:
            print(exc.stderr.strip() or str(exc), file=sys.stderr)
            failed.append(channel)
            continue
        for entry in json.loads(result).get("entries", []):
            if entry and VIDEO_ID.fullmatch(entry.get("id") or ""):
                key = entry["id"]
                writer.writerow((channel, key, entry.get("title", ""), video_url(key)))
    if failed:
        raise ValueError(f"Could not list channel(s) {', '.join(failed)}. Try later or use a direct video URL.")


def frames(args):
    for program in ("ffmpeg", "tesseract") if args.ocr else ("ffmpeg",):
        if not shutil.which(program):
            raise ValueError(f"Install {program} to use this command.")
    source = Path(args.source)
    args.output.mkdir(parents=True, exist_ok=True)
    if not source.is_file():
        url = video_url(args.source)
        source = Path(run(
            "yt-dlp", "--ignore-config", "--no-playlist", "--retries", "0",
            "--socket-timeout", "30", "-f", "bestvideo",
            "--print", "after_move:filepath", "-P", args.output.resolve(),
            "-o", "%(id)s.%(ext)s", url, capture=True,
        ).strip())
    if args.at:
        for seconds in args.at:
            image = args.output / f"at-{seconds}s.png"
            if image.exists():
                image.unlink()
            run(
                "ffmpeg", "-loglevel", "error", "-y", "-ss", seconds, "-i", source,
                "-frames:v", "1", "-update", "1", image,
            )
            if not image.is_file():
                raise ValueError(f"No frame at {seconds}s. Check the video duration.")
            if args.ocr:
                run("tesseract", image, image.with_suffix(""), "-l", args.ocr)
    else:
        run(
            "ffmpeg", "-loglevel", "error", "-y", "-i", source,
            "-vf", f"fps=1/{args.every}:start_time=0:round=up,scale=640:-2",
            "-start_number", 0, args.output / "sample-%05d.jpg",
        )
        print(f"Sample number × {args.every} gives its timestamp in seconds.")


def read_rows(path):
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file, skipinitialspace=True)
        return reader.fieldnames, list(reader)


def identity(row):
    return row["card_id"], row["link"], tuple(int(row[key]) for key in TRAINING)


def normalize_type(kind):
    return kind.replace(" ", "").casefold()


def roster_cards():
    by_player = defaultdict(set)
    for path in (ENGINE.parent / "players").glob("*.csv"):
        for row in read_rows(path)[1]:
            kind = (row.get("card") or "").strip()
            if kind in {"Epic", "BigTime", "Showtime", "Show Time"}:
                by_player[row["name"].strip().casefold(), normalize_type(kind)].add(
                    Decimal(row["rating"].strip())
                )
    return by_player


def validate(row):
    levels = [int(row[key]) for key in TRAINING]
    used = sum(sum((n + 3) // 4 for n in range(1, level + 1)) for level in levels)
    rating = Decimal(row["rating"])
    if (
        not row["card_id"].isdigit() or any(level < 0 for level in levels)
        or not used or used != int(row["points_used"]) or used > int(row["points_available"])
        or not rating.is_finite() or rating <= 0
        or not row["time"] or not VIDEO_ID.search(video_url(row["link"]))
    ):
        raise ValueError(f"Invalid reviewed build for {row['player']} ({row['card_id']}).")


def import_rows(args):
    roster = roster_cards()
    fields, existing = read_rows(BUILDS)
    incoming_fields, incoming = read_rows(args.reviewed)
    required = {"card_id", "player", "type", "link", "time", "rating",
                "points_used", "points_available", *TRAINING}
    if not required <= set(incoming_fields or []):
        raise ValueError("Reviewed CSV must use the builds.csv column names.")

    seen = {identity(row) for row in existing if row["link"]}
    touched = set()
    additions = []
    for row in incoming:
        player = row["player"].strip().casefold(), normalize_type(row["type"])
        if player not in roster or not row["link"]:
            continue
        validate(row)
        key = identity(row)
        if key not in seen:
            seen.add(key)
            additions.append(row)
            touched.add(row["card_id"])

    by_card = defaultdict(list)
    for row in existing + additions:
        if row["card_id"] in touched and row["link"]:
            by_card[row["card_id"]].append(row)
    for card_id, rows in sorted(by_card.items()):
        lowest = min(rows, key=lambda row: Decimal(row["rating"]))
        ratings = roster[lowest["player"].strip().casefold(), normalize_type(lowest["type"])]
        mismatch = " (review roster rating)" if Decimal(lowest["rating"]) not in ratings else ""
        print(f"{lowest['player']} #{card_id}: lowest source rating {lowest['rating']}{mismatch}")

    print(f"{len(additions)} reviewed build(s) {'added' if args.apply else 'to add'}.")
    if args.apply and additions:
        raw = BUILDS.read_bytes()
        ending = "\r\n" if raw.partition(b"\n")[0].endswith(b"\r") else "\n"
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fields, extrasaction="ignore", lineterminator=ending)
        writer.writerows(additions)
        prefix = raw if raw.endswith(b"\n") else raw + ending.encode()
        write_atomic(BUILDS, prefix + output.getvalue().encode("utf-8"))


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("discover", help="List recent uploads from both channels as CSV.")
    listing.add_argument("--limit", type=positive, default=12, help="Maximum uploads per channel.")
    listing.add_argument("--channel", dest="channels", choices=CHANNELS, action="append")
    review = commands.add_parser("frames", help="Sample a local video or one Bilibili video part.")
    review.add_argument("source")
    review.add_argument("output", type=Path)
    review.add_argument("--every", type=positive, default=10)
    review.add_argument("--at", type=nonnegative, nargs="+", help="Exact timestamps in seconds.")
    review.add_argument("--ocr", metavar="LANG", help="Save Tesseract text for --at frames, e.g. eng+chi_sim.")
    ingest = commands.add_parser("import", help="Preview or append reviewed CSV rows.")
    ingest.add_argument("reviewed", type=Path)
    ingest.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.command == "frames" and args.ocr and not args.at:
        parser.error("--ocr requires --at")
    try:
        if args.command == "discover":
            discover(args)
        elif args.command == "frames":
            frames(args)
        elif args.apply:
            with section("import Vearwu builds"):
                import_rows(args)
        else:
            import_rows(args)
    except (OSError, ValueError, TypeError, InvalidOperation, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{getattr(exc, 'stderr', None) or exc}\n")


if __name__ == "__main__":
    main()
