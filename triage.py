#!/usr/bin/env python3
"""Review images in a folder. Move the ones you do not want to a _trash folder.

Usage:
    python3 triage.py <folder>
    python3 triage.py <folder> --match "Screenshot*"
    python3 triage.py <folder> --port 8765

This tool never deletes a file. It only moves a file to <folder>/_trash/ when
you click "Toss" in the browser page. Delete _trash yourself later.
"""

import argparse
import fnmatch
import html
import json
import mimetypes
import os
import shutil
import sys
import time
import urllib.parse
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".tif", ".tiff"}
SKIP_DIRS = {"_trash", ".git", "node_modules", "__pycache__"}
TRASH_NAME = "_trash"


def scan(root: Path, pattern: str | None) -> list[dict]:
    """Return image files under root, oldest first. Skip _trash and hidden dirs."""
    items = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            if Path(name).suffix.lower() not in IMAGE_EXTS:
                continue
            if pattern and not fnmatch.fnmatch(name.lower(), pattern.lower()):
                continue
            full = Path(dirpath) / name
            try:
                st = full.stat()
            except OSError:
                continue
            items.append(
                {
                    "rel": full.relative_to(root).as_posix(),
                    "name": name,
                    "mtime": st.st_mtime,
                    "size": st.st_size,
                }
            )
    items.sort(key=lambda x: x["mtime"])
    return items


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def unique_target(root: Path, rel: str) -> Path:
    target = root / TRASH_NAME / rel
    if not target.exists():
        return target
    base = target.with_suffix("")
    ext = target.suffix
    n = 1
    while True:
        cand = Path(f"{base}.{n}{ext}")
        if not cand.exists():
            return cand
        n += 1


def safe_child(root: Path, rel: str) -> Path | None:
    """Resolve rel under root. Return None if it leaves root or is in _trash."""
    try:
        root_res = root.resolve()
        full = (root_res / rel).resolve()
    except (OSError, ValueError):
        return None
    if full != root_res and root_res not in full.parents:
        return None
    if full == root_res or not full.is_file():
        return None
    parts = full.relative_to(root_res).parts
    if parts and parts[0] == TRASH_NAME:
        return None
    return full


def make_handler(root: Path, pattern: str | None, per_page: int):
    state = {"items": scan(root, pattern)}

    class Handler(BaseHTTPRequestHandler):
        server_version = "ImageTriage/1.0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            if parsed.path in ("/", "/index.html"):
                page = 1
                try:
                    page = max(1, int(query.get("page", ["1"])[0]))
                except ValueError:
                    pass
                self._send(200, self._page(page).encode("utf-8"), "text/html; charset=utf-8")
            elif parsed.path == "/img":
                rel = query.get("p", [""])[0]
                full = safe_child(root, rel)
                if not full:
                    self._send(404, b"not found", "text/plain; charset=utf-8")
                    return
                ctype = mimetypes.guess_type(str(full))[0] or "application/octet-stream"
                try:
                    data = full.read_bytes()
                except OSError:
                    self._send(404, b"not found", "text/plain; charset=utf-8")
                    return
                self._send(200, data, ctype)
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/toss":
                self._send(404, b'{"ok":false}', "application/json")
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"{}")
                rel = str(body.get("path", ""))
            except (ValueError, OSError):
                self._send(400, b'{"ok":false,"error":"bad request"}', "application/json")
                return
            full = safe_child(root, rel)
            if not full:
                self._send(404, b'{"ok":false,"error":"file not found"}', "application/json")
                return
            try:
                target = unique_target(root, full.relative_to(root.resolve()).as_posix())
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(full), str(target))
                log = root / TRASH_NAME / "moved.log"
                with open(log, "a", encoding="utf-8") as f:
                    f.write(
                        f"{datetime.now().isoformat(timespec='seconds')}\t"
                        f"{full.relative_to(root.resolve()).as_posix()}\t"
                        f"{target.relative_to(root.resolve()).as_posix()}\n"
                    )
            except OSError as exc:
                msg = json.dumps({"ok": False, "error": str(exc)})
                self._send(500, msg.encode("utf-8"), "application/json")
                return
            state["items"] = [i for i in state["items"] if i["rel"] != rel]
            out = json.dumps(
                {"ok": True, "trash": target.relative_to(root.resolve()).as_posix()}
            )
            self._send(200, out.encode("utf-8"), "application/json")

        def _page(self, page: int) -> str:
            items = state["items"]
            total = len(items)
            pages = max(1, (total + per_page - 1) // per_page)
            page = min(page, pages)
            start = (page - 1) * per_page
            chunk = items[start : start + per_page]

            cards = []
            for it in chunk:
                rel_q = urllib.parse.quote(it["rel"], safe="")
                when = datetime.fromtimestamp(it["mtime"]).strftime("%Y-%m-%d %H:%M")
                name = html.escape(it["name"])
                rel = html.escape(it["rel"])
                cards.append(
                    f"""
        <article class="card" data-rel="{rel}">
          <a href="/img?p={rel_q}" target="_blank" rel="noopener">
            <img loading="lazy" src="/img?p={rel_q}" alt="{name}">
          </a>
          <div class="meta">
            <div class="name" title="{rel}">{name}</div>
            <div class="sub">{when} &middot; {human_size(it['size'])}</div>
          </div>
          <button class="toss" type="button">Toss</button>
        </article>"""
                )

            if not items:
                body = (
                    '<p class="empty">No images left to review in this folder.</p>'
                    '<p class="empty">You can close this tab. Delete the <code>_trash</code> '
                    "folder yourself when you are sure.</p>"
                )
            else:
                body = (
                    f'<div class="grid">{"".join(cards)}</div>'
                    f'<div class="pager">{self._pager(page, pages)}</div>'
                )

            title_folder = html.escape(str(root))
            pat = html.escape(pattern) if pattern else "all images"
            return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Image triage &middot; {title_folder}</title>
<style>
  :root {{ color-scheme: light dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, sans-serif; padding: 16px; }}
  header {{ display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: baseline;
            justify-content: space-between; margin-bottom: 12px; }}
  h1 {{ font-size: 18px; margin: 0; }}
  .info {{ font-size: 13px; opacity: .75; }}
  .hint {{ font-size: 13px; opacity: .75; margin: 0 0 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap: 12px; }}
  .card {{ border: 1px solid #8884; border-radius: 8px; overflow: hidden;
           display: flex; flex-direction: column; background: #8881; }}
  .card img {{ width: 100%; height: 130px; object-fit: cover; display: block; background: #8882; }}
  .meta {{ padding: 8px 10px 4px; min-width: 0; }}
  .name {{ font-size: 13px; font-weight: 600; white-space: nowrap; overflow: hidden;
           text-overflow: ellipsis; }}
  .sub {{ font-size: 12px; opacity: .7; margin-top: 2px; }}
  .toss {{ margin: 8px 10px 10px; padding: 7px 10px; border-radius: 6px;
           border: 1px solid #c33; background: transparent; color: inherit;
           cursor: pointer; font-size: 13px; }}
  .toss:hover {{ background: #c33; color: #fff; }}
  .toss:disabled {{ opacity: .5; cursor: default; }}
  .card.gone {{ display: none; }}
  .pager {{ margin-top: 16px; display: flex; gap: 12px; align-items: center; font-size: 14px; }}
  .pager a {{ color: inherit; }}
  .empty {{ font-size: 15px; }}
  code {{ background: #8882; padding: 1px 5px; border-radius: 4px; }}
</style>
</head>
<body>
<header>
  <h1>Image triage</h1>
  <div class="info">{total} image(s) &middot; filter: {pat} &middot; oldest first</div>
</header>
<p class="hint">Click <b>Toss</b> to move a file to <code>{TRASH_NAME}/</code>. A move is not a delete:
you can move the file back. Delete <code>{TRASH_NAME}/</code> yourself later.</p>
{body}
<script>
document.querySelectorAll('.toss').forEach(function (btn) {{
  btn.addEventListener('click', function () {{
    var card = btn.closest('.card');
    var rel = card.getAttribute('data-rel');
    btn.disabled = true;
    btn.textContent = 'Moving...';
    fetch('/toss', {{
      method: 'POST',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{path: rel}})
    }}).then(function (r) {{ return r.json(); }}).then(function (res) {{
      if (res.ok) {{
        card.classList.add('gone');
      }} else {{
        btn.disabled = false;
        btn.textContent = 'Toss';
        alert('Could not move: ' + (res.error || 'unknown error'));
      }}
    }}).catch(function () {{
      btn.disabled = false;
      btn.textContent = 'Toss';
      alert('Could not reach the triage server.');
    }});
  }});
}});
</script>
</body>
</html>"""

        def _pager(self, page: int, pages: int) -> str:
            if pages <= 1:
                return f"Page {page} of {pages}"
            out = []
            if page > 1:
                out.append(f'<a href="/?page={page - 1}">&larr; Previous</a>')
            out.append(f"<span>Page {page} of {pages}</span>")
            if page < pages:
                out.append(f'<a href="/?page={page + 1}">Next &rarr;</a>')
            return " ".join(out)

    return Handler, state


def main() -> int:
    ap = argparse.ArgumentParser(description="Review images and move unwanted ones to _trash.")
    ap.add_argument("folder", help="Folder to scan for images")
    ap.add_argument("--match", default=None, help='File name filter, e.g. "Screenshot*"')
    ap.add_argument("--port", type=int, default=8765, help="Local port (default 8765)")
    ap.add_argument("--per-page", type=int, default=60, help="Images per page (default 60)")
    ap.add_argument("--no-browser", action="store_true", help="Do not open the browser")
    args = ap.parse_args()

    root = Path(args.folder).expanduser()
    if not root.is_dir():
        print(f"Not a folder: {root}", file=sys.stderr)
        return 2
    root = root.resolve()

    Handler, state = make_handler(root, args.match, max(1, args.per_page))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        print(f"Could not start on port {args.port}: {exc}", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{args.port}/"
    print(f"Folder: {root}")
    print(f"Filter: {args.match or 'all images'}")
    print(f"Images: {len(state['items'])}")
    print(f"Open:   {url}")
    print(f"Trash:  {root / TRASH_NAME}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped. No files were deleted.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
