# Image triage

A small local tool to look at images in a folder and move the unwanted ones to a
`_trash` folder. It never deletes files. Your eyes decide, not a rule.

Need only Python 3 (no extra packages).

## Run

```bash
python3 triage.py /path/to/folder
```

Open the address it prints (default `http://127.0.0.1:8765/`) if the browser
does not open by itself.

## Options

```bash
python3 triage.py <folder> --match "Screenshot*"   # only names like Screenshot...
python3 triage.py <folder> --port 8765
python3 triage.py <folder> --per-page 60
python3 triage.py <folder> --no-browser
```

## How it stays safe

- The page shows images **oldest first**, with date and size.
- **Toss** moves the file to `<folder>/_trash/` and keeps its relative path.
- If a file with the same name is already in `_trash`, the new one gets a number.
- Every move is written to `_trash/moved.log`.
- Files in `_trash`, hidden folders, and `.git` are skipped on later runs.
- The server listens on `127.0.0.1` only. It does not touch the network.

To restore a file, move it back from `_trash` to its old place. When you are
sure you need nothing back, delete the `_trash` folder yourself.

## Supported images

`.png .jpg .jpeg .gif .webp .bmp .avif .tif .tiff`

## Tip

Run it again later with the same folder to clear new screenshots.
