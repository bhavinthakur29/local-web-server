"""Server assembly: configuration, shared context and lifecycle (start / stop / serve forever)."""

from __future__ import annotations

import os
import socket
import socketserver
import threading
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from typing import Optional, Set

from tekserve_local import auth as auth_mod
from tekserve_local.handler import RequestHandler
from tekserve_local.requestlog import RequestLog


class ConfigError(ValueError):
    """User-facing configuration problem (bad folder, port, passcode...)."""


@dataclass(frozen=True)
class ServerConfig:
    directory: str
    port: int
    passcode: str
    host: str = "0.0.0.0"
    allow_uploads: bool = True
    max_upload_mb: int = 2048  # 0 = unlimited

    def validate(self) -> None:
        if not self.directory or not os.path.isdir(self.directory):
            raise ConfigError("Choose an existing folder to share")
        if not 0 <= self.port <= 65535:  # 0 = let the OS pick (used by tests)
            raise ConfigError("Port must be between 1 and 65535")
        problem = auth_mod.validate_passcode(self.passcode)
        if problem:
            raise ConfigError(problem)
        if self.max_upload_mb < 0:
            raise ConfigError("Max upload size cannot be negative")


class ServerContext:
    """Everything a request handler needs; shared by all connections."""

    def __init__(self, cfg: ServerConfig):
        self.root = os.path.realpath(cfg.directory)
        self.auth = auth_mod.AuthManager(cfg.passcode)
        self.log = RequestLog()
        self.allow_uploads = cfg.allow_uploads
        self.max_upload_bytes = cfg.max_upload_mb * 1024 * 1024


class TekServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    # On Windows SO_REUSEADDR lets a second process steal a live port, so keep it POSIX-only.
    allow_reuse_address = os.name != "nt"

    def __init__(self, cfg: ServerConfig):
        cfg.validate()
        self.ctx = ServerContext(cfg)
        self._thread: Optional[threading.Thread] = None
        self._conns: Set[socket.socket] = set()
        self._conn_lock = threading.Lock()
        super().__init__((cfg.host, cfg.port), RequestHandler)  # binds immediately: errors surface here

    def server_bind(self) -> None:
        # HTTPServer.server_bind() calls getfqdn(), a reverse-DNS lookup that can stall startup.
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = self.server_address[1]

    def get_request(self):
        request, addr = super().get_request()
        with self._conn_lock:
            self._conns.add(request)
        return request, addr

    def shutdown_request(self, request) -> None:
        with self._conn_lock:
            self._conns.discard(request)
        super().shutdown_request(request)

    def handle_error(self, request, client_address) -> None:
        pass  # dropped connections are routine; nothing useful to print in a windowed app

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> None:
        """Serve in a background thread (GUI use)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.25}, daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Stop accepting connections and cut off in-flight transfers."""
        if self._thread is not None:
            self.shutdown()
            self._thread.join(timeout=5)
            self._thread = None
        self.server_close()
        with self._conn_lock:
            conns = list(self._conns)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
