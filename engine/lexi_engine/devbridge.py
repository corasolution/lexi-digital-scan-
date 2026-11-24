"""Browser dev bridge: run the React UI in a normal browser against the real engine.

    python -m lexi_engine.devbridge --root ~/LexiScanArchive --port 8765
    (then `npm run dev` in app/ and open http://localhost:1420)

POST /rpc        {"method": "...", "params": {...}}  -> {"result": ...} | {"error": {...}}
GET  /events     Server-Sent Events: progress, phone.capture
GET  /file?path= serves a file inside the archive root (stand-in for Tauri's asset protocol)

Local development only: binds 127.0.0.1, no auth.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .server import Engine


class BridgeEngine(Engine):
    def __init__(self):
        super().__init__(out=None)
        self.waiters: dict = {}
        self.subscribers: list[queue.Queue] = []
        self.wlock = threading.Lock()
        self.counter = 0

    def emit(self, obj: dict) -> None:
        if "event" in obj:
            for q in list(self.subscribers):
                q.put(obj)
            return
        with self.wlock:
            w = self.waiters.get(obj.get("id"))
        if w:
            w["msg"] = obj
            w["ev"].set()

    def rpc(self, method: str, params: dict) -> dict:
        with self.wlock:
            self.counter += 1
            rid = self.counter
            w = {"ev": threading.Event(), "msg": None}
            self.waiters[rid] = w
        self.handle({"id": rid, "method": method, "params": params})
        w["ev"].wait()
        with self.wlock:
            self.waiters.pop(rid, None)
        return w["msg"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    eng = BridgeEngine()
    eng.rpc("archive.open", {"root": a.root})
    root = Path(a.root).expanduser().resolve()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *x):
            pass

        def cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "content-type")

        def do_OPTIONS(self):
            self.send_response(204)
            self.cors()
            self.end_headers()

        def do_POST(self):
            if self.path != "/rpc":
                return self.send_error(404)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            msg = eng.rpc(body["method"], body.get("params") or {})
            b = json.dumps(msg, ensure_ascii=False, default=str).encode()
            self.send_response(200)
            self.cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/file":
                p = Path(parse_qs(u.query).get("path", [""])[0]).resolve()
                if root not in p.parents or not p.is_file():
                    return self.send_error(403)
                data = p.read_bytes()
                self.send_response(200)
                self.cors()
                self.send_header("Content-Type", mimetypes.guess_type(p.name)[0] or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            if u.path == "/events":
                q: queue.Queue = queue.Queue()
                eng.subscribers.append(q)
                self.send_response(200)
                self.cors()
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while True:
                        try:
                            ev = q.get(timeout=15)
                            self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    eng.subscribers.remove(q)
                return
            self.send_error(404)

    print(f"Lexi engine dev bridge on http://127.0.0.1:{a.port}  (archive {root})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
