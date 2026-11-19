"""Remove this worker's disposable document paths from Studio's shared per-user recent list."""

import base64
import json
import os
from pathlib import Path
import time
import uuid
from storage import write_json


def _rows(blob):
    value = json.loads(blob.decode("utf-8-sig"))
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("Paths"), list)
        or not all(isinstance(p, str) for p in value["Paths"])
    ):
        raise ValueError("Unknown recent-file layout")
    return value


class RecentFiles:
    def __init__(self, path=None, journal_dir=None):
        self.path = Path(path or Path.home() / "AppData/LocalLow/pixiv/VRoid Studio/file_access_history.json")
        self.owned = set()
        self.journal = None
        if journal_dir is not None:
            journal_dir.mkdir(exist_ok=True, parents=True)
            self.journal = journal_dir / (uuid.uuid4().hex + ".json")
        try:
            self.before = self.path.read_bytes()
            _rows(self.before)
        except (OSError, ValueError):
            self.before = None

    def add(self, path):
        self.owned.add(os.path.normcase(os.path.normpath(str(path))))
        if self.journal:
            write_json(
                self.journal,
                {
                    "before": base64.b64encode(self.before).decode() if self.before else None,
                    "owned": sorted(self.owned),
                },
            )

    def restore(self):
        result = self._restore()
        if self.journal and result["status"] in (
            "no_private_paths",
            "unchanged",
            "restored",
            "removed_private_entries",
        ):
            self.journal.unlink(missing_ok=True)
        return result

    @classmethod
    def recover(cls, directory, path=None):
        for journal in sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
            try:
                data = json.loads(journal.read_text("utf8"))
                history = cls(path)
                history.before = base64.b64decode(data["before"], validate=True) if data["before"] else None
                if history.before:
                    _rows(history.before)
                history.owned = set(data["owned"])
                if not all(
                    Path(p).is_absolute()
                    and Path(p).suffix.lower() == ".vroid"
                    and Path(p).name.startswith(("document-", "native-save-"))
                    for p in history.owned
                ):
                    continue
                history.journal = journal
                history.restore()
            except (OSError, ValueError, TypeError, KeyError):
                continue

    def _restore(self):
        import win32con, win32file, pywintypes

        if not self.owned:
            return {"status": "no_private_paths"}
        for _ in range(8):
            try:
                handle = win32file.CreateFile(
                    str(self.path),
                    win32con.GENERIC_READ | win32con.GENERIC_WRITE,
                    0,
                    None,
                    win32con.OPEN_EXISTING,
                    win32con.FILE_ATTRIBUTE_NORMAL,
                    None,
                )
                break
            except pywintypes.error as exc:
                if exc.winerror not in (32, 33):
                    return {"status": "unavailable", "winerror": exc.winerror}
                time.sleep(0.06)
        else:
            return {"status": "busy"}
        try:
            length = win32file.GetFileSize(handle)
            if not (0 < length < 2**20):
                return {"status": "unrecognized"}
            _, raw = win32file.ReadFile(handle, length)
            current = _rows(raw)
            kept = [p for p in current["Paths"] if os.path.normcase(os.path.normpath(p)) not in self.owned]
            count = len(current["Paths"]) - len(kept)
            if not count:
                return {"status": "unchanged"}
            current["Paths"] = kept
            desired = None
            if self.before:
                previous = _rows(self.before)
                # Only undo tail eviction when the other entries/fields match the starting history.
                displaced = len(previous["Paths"]) - len(kept)
                if (
                    0 <= displaced <= count
                    and kept == previous["Paths"][: len(kept)]
                    and {**previous, "Paths": kept} == current
                ):
                    desired = self.before
            if desired is None:
                desired = json.dumps(current, ensure_ascii=False, indent=2).encode("utf8")
                if raw.startswith(b"\xef\xbb\xbf"):
                    desired = b"\xef\xbb\xbf" + desired

            def write(value):
                win32file.SetFilePointer(handle, 0, win32con.FILE_BEGIN)
                _, written = win32file.WriteFile(handle, value)
                if written != len(value):
                    raise OSError("Incomplete recent-file write")
                win32file.SetEndOfFile(handle)
                win32file.FlushFileBuffers(handle)

            try:
                write(desired)
            except OSError:
                write(raw)
                raise
            return {
                "status": "restored" if desired == self.before else "removed_private_entries",
                "count": count,
            }
        except (OSError, ValueError) as exc:
            return {"status": "cleanup_incomplete", "error": str(exc)}
        finally:
            handle.Close()
