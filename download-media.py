#!/usr/bin/env python3

from __future__ import annotations

import argparse
import csv
import html
import mimetypes
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Dict, Iterable, Tuple
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

try:
    from curl_cffi import requests
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "download-media.py requires curl_cffi. Run it with `.venv/bin/python download-media.py` "
        "or install project dependencies first."
    ) from exc

DEFAULT_CSV = "uap-csv.csv"
DEFAULT_OUTPUT_DIR = "downloads"
DEFAULT_TIMEOUT = 120
DEFAULT_DVIDS_API_KEY = "key-68bb60d16b35e"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
IMPERSONATE = "chrome124"


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def slugify(value: str, fallback: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_only).strip("-").lower()
    return slug or fallback


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Download PDF, image, and DVIDS video assets from the UAP CSV.")
    parser.add_argument("csv_path", nargs="?", default=DEFAULT_CSV, help=f"CSV file to process. Default: {DEFAULT_CSV}")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help=f"Directory for downloaded files. Default: {DEFAULT_OUTPUT_DIR}")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"HTTP timeout in seconds. Default: {DEFAULT_TIMEOUT}")
    parser.add_argument(
        "--dvids-api-key",
        default=DEFAULT_DVIDS_API_KEY,
        help="DVIDS API key used to resolve HLS playlists for video rows.",
    )
    return parser.parse_args()


def read_csv_rows(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        rows = []
        for row in csv.DictReader(handle):
            cleaned = {}
            for key, value in row.items():
                normalized_key = clean_text(key)
                if not normalized_key:
                    continue
                cleaned[normalized_key] = clean_text(value)
            rows.append(cleaned)
    return rows


def http_get(url: str, timeout: int) -> Tuple[bytes, str, Dict[str, str], int]:
    hostname = (urlparse(url).hostname or "").lower()
    if hostname.endswith("war.gov"):
        return http_get_impersonated(url, timeout)
    return http_get_stdlib(url, timeout)


def http_get_impersonated(url: str, timeout: int) -> Tuple[bytes, str, Dict[str, str], int]:
    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        impersonate=IMPERSONATE,
        timeout=timeout,
    )
    response.raise_for_status()
    return response.content, str(response.url), dict(response.headers.items()), response.status_code


def http_get_stdlib(url: str, timeout: int) -> Tuple[bytes, str, Dict[str, str], int]:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=timeout) as response:
        return response.read(), response.geturl(), dict(response.headers.items()), response.status


def choose_extension(url: str, headers: Dict[str, str], default: str = ".bin") -> str:
    suffix = Path(urlparse(url).path).suffix
    if suffix:
        return suffix

    content_type = headers.get("Content-Type", "").split(";")[0].strip()
    guessed = mimetypes.guess_extension(content_type)
    return guessed or default


def title_fields(row: dict[str, str]) -> tuple[str, str]:
    catalog_title = clean_text(row.get("Title", ""))
    video_title = clean_text(row.get("Video Title", ""))
    effective_title = video_title or catalog_title or "untitled"
    return catalog_title, effective_title


def write_metadata(path: Path, metadata: Dict[str, str], row: dict[str, str]) -> None:
    lines = ["CSV Metadata:"]
    for key, value in row.items():
        lines.append(f"{key}: {value}")
    lines.append("")
    lines.append("Resolved Metadata:")
    for key, value in metadata.items():
        lines.append(f"{key}: {value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def download_file(url: str, destination: Path, timeout: int) -> Dict[str, str]:
    payload, final_url, headers, status = http_get(url, timeout)
    destination.write_bytes(payload)
    return {
        "source_url": url,
        "final_url": final_url,
        "http_status": str(status),
        "content_type": headers.get("Content-Type", ""),
    }


def video_page_url(video_id: str) -> str:
    return f"https://www.dvidshub.net/video/{video_id}"


def hls_url(video_id: str, api_key: str) -> str:
    return f"https://api.dvidshub.net/hls/video/{video_id}.m3u8?api_key={api_key}"


def resolve_hls_playlist(video_id: str, api_key: str, timeout: int) -> tuple[str, str]:
    master_url = hls_url(video_id, api_key)
    payload, final_url, _, _ = http_get(master_url, timeout)
    manifest_text = payload.decode("utf-8", errors="ignore")
    for line in manifest_text.splitlines():
        candidate = line.strip()
        if candidate and not candidate.startswith("#"):
            return master_url, urljoin(final_url, candidate)
    return master_url, final_url


def extract_og_image(html_text: str) -> str:
    match = re.search(
        r'<meta\s+property="og:image"\s+content="([^"]+)"',
        html_text,
        flags=re.IGNORECASE,
    )
    return html.unescape(match.group(1)) if match else ""


def resolve_video_thumbnail(row: dict[str, str], timeout: int) -> str:
    csv_thumbnail = clean_text(row.get("Modal Image", ""))
    if csv_thumbnail:
        return csv_thumbnail

    video_id = clean_text(row.get("DVIDS Video ID", ""))
    if not video_id:
        return ""

    try:
        payload, _, _, _ = http_get(video_page_url(video_id), timeout)
    except Exception:
        return ""

    return extract_og_image(payload.decode("utf-8", errors="ignore"))


def ensure_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for video downloads but was not found on PATH.")
    return ffmpeg


def download_video(playlist_url: str, destination: Path) -> None:
    ffmpeg = ensure_ffmpeg()
    command = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-i",
        playlist_url,
        "-c",
        "copy",
        str(destination),
    ]
    subprocess.run(command, check=True)


def iter_rows(rows: Iterable[dict[str, str]]) -> Iterable[tuple[int, dict[str, str]]]:
    for index, row in enumerate(rows, start=2):
        if any(clean_text(value) for value in row.values()):
            yield index, row


def main() -> int:
    args = parse_args()
    csv_path = Path(args.csv_path)
    output_root = Path(args.output_dir)
    rows = read_csv_rows(csv_path)

    counts = {"PDF": 0, "IMG": 0, "VID": 0, "SKIP": 0}

    for row_number, row in iter_rows(rows):
        asset_type = clean_text(row.get("Type", "")).upper()
        catalog_title, effective_title = title_fields(row)
        slug = slugify(catalog_title or effective_title, fallback=f"row-{row_number}")

        try:
            if asset_type in {"PDF", "IMG"}:
                source_url = clean_text(row.get("PDF | Image Link", ""))
                if not source_url:
                    raise ValueError("missing 'PDF | Image Link'")

                folder = output_root / ("pdfs" if asset_type == "PDF" else "images")
                folder.mkdir(parents=True, exist_ok=True)

                payload, final_url, headers, status = http_get(source_url, args.timeout)
                extension = choose_extension(final_url, headers, default=".pdf" if asset_type == "PDF" else ".img")
                media_path = folder / f"{slug}{extension}"
                media_path.write_bytes(payload)

                metadata = {
                    "row_number": str(row_number),
                    "asset_type": asset_type,
                    "catalog_title": catalog_title,
                    "effective_title": effective_title,
                    "source_url": source_url,
                    "final_url": final_url,
                    "http_status": str(status),
                    "content_type": headers.get("Content-Type", ""),
                }

                thumbnail_url = clean_text(row.get("Modal Image", ""))
                if thumbnail_url:
                    thumb_dir = output_root / "thumbnails"
                    thumb_dir.mkdir(parents=True, exist_ok=True)
                    thumb_meta = download_file(thumbnail_url, thumb_dir / f"{slug}{Path(urlparse(thumbnail_url).path).suffix or '.jpg'}", args.timeout)
                    metadata["thumbnail_url"] = thumb_meta["final_url"]

                write_metadata(media_path.with_suffix(media_path.suffix + ".txt"), metadata, row)
                counts[asset_type] += 1
                print(f"[{asset_type}] {row_number}: {media_path}")
                continue

            if asset_type == "VID":
                video_id = clean_text(row.get("DVIDS Video ID", ""))
                if not video_id:
                    raise ValueError("missing 'DVIDS Video ID'")

                folder = output_root / "videos"
                folder.mkdir(parents=True, exist_ok=True)
                video_path = folder / f"{slug}.mp4"
                master_playlist, media_playlist = resolve_hls_playlist(video_id, args.dvids_api_key, args.timeout)
                download_video(media_playlist, video_path)

                metadata = {
                    "row_number": str(row_number),
                    "asset_type": asset_type,
                    "catalog_title": catalog_title,
                    "effective_title": effective_title,
                    "dvids_video_id": video_id,
                    "dvids_page_url": video_page_url(video_id),
                    "playlist_url": master_playlist,
                    "media_playlist_url": media_playlist,
                }

                thumbnail_url = resolve_video_thumbnail(row, args.timeout)
                if thumbnail_url:
                    thumb_dir = output_root / "thumbnails"
                    thumb_dir.mkdir(parents=True, exist_ok=True)
                    thumb_suffix = Path(urlparse(thumbnail_url).path).suffix or ".jpg"
                    download_file(thumbnail_url, thumb_dir / f"{slug}{thumb_suffix}", args.timeout)
                    metadata["thumbnail_url"] = thumbnail_url

                write_metadata(video_path.with_suffix(video_path.suffix + ".txt"), metadata, row)
                counts[asset_type] += 1
                print(f"[{asset_type}] {row_number}: {video_path}")
                continue

            counts["SKIP"] += 1
            print(f"[SKIP] {row_number}: unsupported type {asset_type or '<blank>'}")
        except Exception as exc:
            print(f"[ERROR] {row_number}: {catalog_title or effective_title or slug}: {exc}", file=sys.stderr)

    print(
        "Summary: "
        f"PDF={counts['PDF']} "
        f"IMG={counts['IMG']} "
        f"VID={counts['VID']} "
        f"SKIP={counts['SKIP']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
