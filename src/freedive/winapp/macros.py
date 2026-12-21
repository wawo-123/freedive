"""Named Jianying navigation sequences. Never persist transcripts or window IDs."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

from .. import video

MAX_ROUTINES = 32
_WRITE_LOCK = threading.Lock()  # The desktop has a single-instance lock.


class MacroError(ValueError):
    pass


class Macros:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else None

    @property
    def path(self):
        from .secrets import app_data_dir
        root = self.directory if self.directory is not None else app_data_dir()
        return root / "routines" / "navigation.json"

    def _load(self):
        path = self.path
        if not path.exists():
            return {}
        try:
            if path.is_symlink() or path.stat().st_size > 131072:
                raise ValueError
            if sys.platform == "win32":
                from ..win_acl import trusted
                if not trusted(path, private=True) or not trusted(path.parent, private=True):
                    raise ValueError
            data = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(data, list) or len(data) > MAX_ROUTINES):
                raise ValueError
            records = {}
            for item in data:
                if not isinstance(item, dict) or set(item) != {"title", "keys", "ops"}:
                    raise ValueError
                title = item["title"]
                if (not isinstance(title, str) or title in records or
                        video.routine_request("在剪映里保存流程" + title) != ("save", title)):
                    raise ValueError
                editor = video.Editor.parse(dict(app="jianying", scope="0" * 32, keys=item["keys"]))
                video.navigation_lines(editor, item["ops"])
                records[title] = item
            return records
        except (ValueError, OSError, RecursionError) as exc:
            raise MacroError("流程文件损坏或权限异常，已停止，未覆盖原文件。") from exc

    def _write(self, records):
        path = self.path
        if sys.platform == "win32":
            from ..win_acl import private_dir
            private_dir(path.parent, control=True)
        else:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(list(records.values()), f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    def remember(self, editor, title, ops):
        video.navigation_lines(editor, ops)
        if video.routine_request("在剪映里保存流程" + title) != ("save", title):
            raise MacroError("请使用简短的流程名。")
        with _WRITE_LOCK:
            records = self._load()
            item = dict(title=title, keys=editor.keys, ops=list(ops))
            if title in records and records[title] != item:
                raise MacroError("已有同名流程，请换一个名字。")
            if title not in records and len(records) >= MAX_ROUTINES:
                raise MacroError("已保存 32 条流程，请先清理旧流程。")
            records[title] = item
            self._write(records)

    def names(self, editor):
        return [title for title, r in self._load().items()
                if editor.app == "jianying" and editor.keys == r["keys"]]

    def resolve(self, editor, title):
        record = self._load().get(title)
        if not record:
            raise MacroError("找不到这个流程。可说「在剪映里查看流程」。")
        if editor.app != "jianying" or record["keys"] != editor.keys:
            raise MacroError("剪映键位已变化，未回放。请核对快捷键方案。")
        video.navigation_lines(editor, record["ops"])
        return record["ops"]
