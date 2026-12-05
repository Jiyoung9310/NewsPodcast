"""Local HTTP server with byte-range (206 Partial Content) support for podcast streaming."""

from __future__ import annotations

import functools
import os
import re
import socket
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def detect_lan_ip() -> str:
    """Best-effort LAN IPv4 detection without sending packets."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class RangeHTTPRequestHandler(SimpleHTTPRequestHandler):
    """HTTP handler supporting Range requests so mobile podcast players can seek reliably."""

    def send_head(self):  # noqa: ANN201
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()

        ctype = self.guess_type(path)
        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None

        try:
            fs = os.fstat(f.fileno())
            file_len = fs.st_size
            range_header = self.headers.get("Range")

            if range_header:
                match = _RANGE_RE.match(range_header.strip())
                if not match:
                    self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, "Invalid Range")
                    f.close()
                    return None

                start_str, end_str = match.groups()
                if not start_str and not end_str:
                    self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, "Empty Range")
                    f.close()
                    return None

                if start_str:
                    start = int(start_str)
                    end = int(end_str) if end_str else file_len - 1
                else:
                    suffix_len = int(end_str)
                    start = max(0, file_len - suffix_len)
                    end = file_len - 1

                if start >= file_len or start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{file_len}")
                    self.end_headers()
                    f.close()
                    return None

                end = min(end, file_len - 1)
                chunk_len = end - start + 1
                f.seek(start)
                self._range_remaining = chunk_len

                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_len}")
                self.send_header("Content-Length", str(chunk_len))
                self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
                self.end_headers()
                return f

            self._range_remaining = None
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(file_len))
            self.send_header("Last-Modified", self.date_time_string(fs.st_mtime))
            self.end_headers()
            return f
        except Exception:
            f.close()
            raise

    def copyfile(self, source, outputfile) -> None:  # noqa: ANN001
        remaining = getattr(self, "_range_remaining", None)
        if remaining is None:
            super().copyfile(source, outputfile)
            return

        bufsize = 64 * 1024
        while remaining > 0:
            data = source.read(min(bufsize, remaining))
            if not data:
                break
            outputfile.write(data)
            remaining -= len(data)

    def guess_type(self, path: str) -> str:
        if path.endswith(".xml"):
            return "application/rss+xml; charset=utf-8"
        if path.endswith(".mp3"):
            return "audio/mpeg"
        return super().guess_type(path)


def create_range_server(output_dir: Path, host: str = "0.0.0.0", port: int = 8765) -> ThreadingHTTPServer:
    handler = functools.partial(RangeHTTPRequestHandler, directory=str(output_dir.resolve()))
    return ThreadingHTTPServer((host, port), handler)
