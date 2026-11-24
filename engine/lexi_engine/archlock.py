"""One station per archive: a lock file with a heartbeat.

SQLite over a network share (SMB/NFS) is NOT safe for two writers — two scan stations opening
the same archive folder would sooner or later corrupt catalog.db. So `archive.open` takes
`archive.lock` (station name, install id, process id, heartbeat every 30 s). Another station —
or a second copy of the app on the same PC — gets a clear "in use by …" refusal. A lock whose
heartbeat is older than STALE seconds (the other station crashed or lost the network) can be
taken over with force=True (the UI asks first), which is recorded in PREMIS. A lock left by a
crashed copy of the app on the SAME PC is taken back automatically.

Real multi-station work (several scan PCs feeding one archive) needs a catalogue server — see
CLAUDE.md §10 "Multi-station"; this lock only makes the unsafe set-up impossible.
"""
from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path

HEARTBEAT = 30
STALE = 180


class ArchiveInUse(PermissionError):
    pass


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, ProcessLookupError):
        return False


def _station() -> str:
    return os.environ.get("COMPUTERNAME") or socket.gethostname()


class ArchiveLock:
    def __init__(self, root: Path, install_id: str):
        self.path = Path(root) / "archive.lock"
        self.me = {"station": _station(), "install_id": install_id, "pid": os.getpid()}
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    def holder(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return None

    def _mine(self, h: dict | None) -> bool:
        return bool(h) and h.get("install_id") == self.me["install_id"] and h.get("pid") == self.me["pid"]

    def acquire(self, force: bool = False) -> dict:
        h = self.holder()
        took_over = None
        if h and not self._mine(h):
            age = time.time() - float(h.get("heartbeat", 0))
            same_pc = h.get("install_id") == self.me["install_id"]
            if same_pc and not _alive(int(h.get("pid", 0))):
                took_over = h                       # this PC's own app crashed: safe to take back
            elif not force:
                if age < STALE:
                    raise ArchiveInUse(f"this archive is open on {h.get('station', '?')} (since {h.get('since', '?')}) — "
                                       "close it there first. Two stations writing one archive would corrupt it.")
                raise ArchiveInUse(f"this archive was open on {h.get('station', '?')}, last seen {int(age // 60)} min ago — "
                                   "if that station is closed, open it again with “Take over”")
            else:
                took_over = h
        self._write(since=time.strftime("%Y-%m-%d %H:%M"))
        self._stop.clear()
        if not self._t or not self._t.is_alive():
            self._t = threading.Thread(target=self._beat, daemon=True)
            self._t.start()
        return {"station": self.me["station"], "took_over": took_over}

    def _write(self, since: str | None = None) -> None:
        cur = self.holder() if since is None else None
        data = {**self.me, "since": since or (cur or {}).get("since"), "heartbeat": time.time()}
        tmp = self.path.with_name(f".archive.lock.{os.getpid()}")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self.path)

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT):
            h = self.holder()
            if h and not self._mine(h):        # someone forced a take-over: stop writing
                return
            try:
                self._write()
            except OSError:
                pass

    def release(self) -> None:
        self._stop.set()
        if self._mine(self.holder()):
            try:
                self.path.unlink()
            except OSError:
                pass
