"""Per-user desktop instance lock and local window activation."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class DesktopInstance(QObject):
    activated = Signal()

    def __init__(self, directory: Path):
        super().__init__()
        self._lock = QLockFile(str(directory / "desktop.lock"))
        self._lock.setStaleLockTime(0)  # A live session can run for days.
        self._name = "Freefall-" + sha256(str(directory.resolve()).casefold().encode()).hexdigest()[:24]
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._activate)

    def acquire(self) -> bool:
        if not self._lock.tryLock(0):
            if self._lock.error() != QLockFile.LockError.LockFailedError:
                raise OSError("Cannot lock Freefall desktop settings directory")
            socket = QLocalSocket()
            socket.connectToServer(self._name)
            if socket.waitForConnected(1000):
                socket.disconnectFromServer()
            return False
        if not self._server.listen(self._name):
            self._lock.unlock()
            raise OSError(self._server.errorString())
        return True

    def _activate(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.close()
            socket.deleteLater()
        self.activated.emit()

    def close(self) -> None:
        self._server.close()
        self._lock.unlock()
