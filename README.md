# UAP Media Downloader

This repository includes a CSV-driven downloader for the current `uap-csv.csv` schema.

`download-media.py` supports:

- `Type=PDF` via `PDF | Image Link`
- `Type=IMG` via `PDF | Image Link`
- `Type=VID` via `DVIDS Video ID`
- optional thumbnails from `Modal Image` or, for DVIDS videos, the public DVIDS page when a thumbnail exists

The downloader normalizes CSV titles before naming files, so embedded newlines and extra spacing in the sheet do not leak into filenames or metadata.

## Expected CSV Columns

The script reads the columns already present in `uap-csv.csv`, including:

- `Title`
- `Type`
- `DVIDS Video ID`
- `Video Title`
- `PDF | Image Link`
- `Modal Image`

## Usage

```bash
uv run python3 download-media.py
```

Optional flags:

```bash
.venv/bin/python download-media.py uap-csv.csv \
  --output-dir downloads \
  --timeout 120 \
  --dvids-api-key key-68bb60d16b35e
```

Requirements:

- `uv` installed and set up for the project
- `ffmpeg` available on `PATH` for `Type=VID`

## Output Layout

```text
downloads/pdfs/<title>.pdf
downloads/images/<title>.<ext>
downloads/videos/<title>.mp4
downloads/thumbnails/<title>.<ext>
```

Each downloaded asset also gets a sidecar metadata file at `<asset>.<ext>.txt` containing the original CSV row plus resolved download metadata.
