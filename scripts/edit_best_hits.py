#!/usr/bin/env python3
"""Run a local drag-and-drop organizer for every photography gallery."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import secrets
import threading
from urllib.parse import parse_qs, unquote, urlsplit

from photography_order import (BEST_HITS, ORDER_FILE, FIGURE, GALLERY, PREVIEW, SOURCE,
                              discover_galleries, figures_from, load_orders, reorder_page,
                              update_cover, validate_order, version)
from sync_instagram import commit_sync, SyncError


def reorder_pages(page: str, home: str, order: list[str], base_version: str,
                  gallery_name: str = BEST_HITS) -> tuple[str, str]:
    if base_version != version(page):
        raise ValueError("The gallery changed. Reload the organizer before saving.")
    validate_order(order, figures_from(page))
    page = reorder_page(page, order)
    return page, update_cover(home, gallery_name, page)


def save_order(root: Path, order: list[str], base_version: str,
               gallery_name: str = BEST_HITS) -> str:
    if not isinstance(gallery_name, str) or gallery_name not in {gallery['filename'] for gallery in discover_galleries(root)}:
        raise ValueError("Choose one of the available photo galleries.")
    page_path = root / gallery_name
    home_path = root / "photography.html"
    page_bytes, home_bytes = page_path.read_bytes(), home_path.read_bytes()
    page, home = reorder_pages(page_bytes.decode("utf-8"), home_bytes.decode("utf-8"), order,
                               base_version, gallery_name)
    page = page.replace("\r\n", "\n").replace("\n", "\r\n" if b"\r\n" in page_bytes else "\n")
    home = home.replace("\r\n", "\n").replace("\n", "\r\n" if b"\r\n" in home_bytes else "\n")
    orders = load_orders(root)
    orders[gallery_name] = order
    saved = json.dumps({"version": 1, "galleries": orders}, indent=2, ensure_ascii=False) + "\n"
    commit_sync({}, home_path, home, game_pages={gallery_name: page, ORDER_FILE: saved})
    return version(page)


class EditorHandler(BaseHTTPRequestHandler):
    def send_bytes(self, data: bytes, mime: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def json_response(self, value: dict, status: int = 200) -> None:
        self.send_bytes(json.dumps(value).encode("utf-8"), "application/json; charset=utf-8", status)

    def valid_host(self) -> bool:
        return self.headers.get("Host") in self.server.hosts

    def do_GET(self) -> None:
        if not self.valid_host():
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path in ("/", "/_best-hits-editor", "/_photo-organizer"):
            galleries = discover_galleries(self.server.root)
            selected = parse_qs(urlsplit(self.path).query).get("gallery", [BEST_HITS])[0]
            gallery = next((item for item in galleries if item["filename"] == selected), None)
            if gallery is None:
                self.send_error(404, "Photo gallery not found")
                return
            page = (self.server.root / selected).read_bytes().decode("utf-8")
            config = json.dumps({"token": self.server.token, "version": version(page),
                                 "gallery": selected, "title": gallery["title"],
                                 "galleries": galleries, "saveUrl": "/_gallery-order"}).replace("<", "\u003c")
            extra = ('<link rel="stylesheet" href="/_best-hits-editor.css">'
                     f'<script id="best-hits-editor-config" type="application/json">{config}</script>'
                     '<script src="/_best-hits-editor.js"></script>')
            self.send_bytes(page.replace("</body>", extra + "</body>").encode("utf-8"), "text/html; charset=utf-8")
            return
        if path in ("/_best-hits-editor.css", "/_best-hits-editor.js"):
            suffix = path.rsplit(".", 1)[1]
            file = Path(__file__).with_name("best_hits_editor." + suffix)
        else:
            relative = Path(unquote(path).lstrip("/"))
            file = (self.server.root / relative).resolve()
            allowed = relative.parts and (relative.parts[0] == "assets" or len(relative.parts) == 1)
            if (not allowed or not file.is_relative_to(self.server.root)
                    or file.suffix.lower() not in {".html", ".css", ".js", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".woff2"}
                    or not file.is_file()):
                self.send_error(404)
                return
        self.send_bytes(file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    def do_POST(self) -> None:
        if (not self.valid_host() or urlsplit(self.path).path not in ("/_best-hits-order", "/_gallery-order")
                or self.headers.get("Origin") not in self.server.origins
                or not secrets.compare_digest(self.headers.get("X-Editor-Token", ""), self.server.token)):
            self.json_response({"error": "This request must come from the local photo organizer."}, 403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 262144:
                raise ValueError("The order is too large or empty.")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("An order and gallery version are required.")
            with self.server.save_lock:
                new_version = save_order(self.server.root, payload.get("order"), payload.get("version"),
                                         payload.get("gallery", BEST_HITS))
            self.json_response({"version": new_version})
        except (ValueError, OSError, SyncError) as error:
            self.json_response({"error": str(error)}, 409 if "gallery changed" in str(error).lower() else 400)

    def log_message(self, format: str, *args) -> None:
        pass


def create_server(root: Path, port: int = 8765) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), EditorHandler)
    server.root = root.resolve()
    server.token = secrets.token_urlsafe(32)
    server.save_lock = threading.Lock()
    port = server.server_port
    server.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    server.origins = {"http://" + host for host in server.hosts}
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not discover_galleries(args.root):
        parser.error("No photo galleries were found in this folder.")
    server = create_server(args.root, args.port)
    print(f"Photo organizer: http://127.0.0.1:{server.server_port}/_photo-organizer", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
