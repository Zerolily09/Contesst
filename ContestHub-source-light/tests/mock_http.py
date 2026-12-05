"""Mock HTTP server để TIÊM LỖI mạng (offline, không phụ thuộc gói ngoài).

Một server duy nhất cho cả bộ test thất bại: mỗi `path` có một HÀNG ĐỢI phản hồi,
trả lần lượt (phần tử cuối lặp lại mãi). Nhờ vậy diễn được cả kịch bản
"401 rồi 200" mà không cần thêm server thứ hai.

    srv = MockServer()
    srv.on("/api/bff/contest", reply(500, "boom"), json_reply({"currentWeek": {...}}))
    Session().get(srv.url + "/api/bff/contest")     # 500, lần sau 200
    srv.close()

Chỉ dùng trong test: `unittest` + stdlib.
"""
from __future__ import annotations

import gzip
import json
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOGIN_HTML = ("<!doctype html><html><head><title>Đăng nhập</title></head>"
              "<body><form id=\"login\"><input name=\"email\">"
              "<button>Đăng nhập</button></form></body></html>")


class Reply:
    """1 phản hồi.

    `reset`   = gửi nửa chừng rồi cắt kết nối (RST).
    `length`  = ghi ĐÈ header Content-Length (số, hoặc None để bỏ hẳn header)
                → diễn cảnh server nói dối về độ dài body.
    """

    __slots__ = ("status", "body", "headers", "sleep", "reset", "length",
                 "negotiate_gzip")

    def __init__(self, status=200, body=b"", headers=None, sleep=0.0, reset=False,
                 length="auto", negotiate_gzip=False):
        self.status = status
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.body = body
        self.headers = headers or {}
        self.sleep = sleep
        self.reset = reset
        self.length = length
        self.negotiate_gzip = negotiate_gzip


def reply(status=200, body=b"", headers=None, sleep=0.0, reset=False,
          length="auto", negotiate_gzip=False) -> Reply:
    return Reply(status, body, headers, sleep, reset, length, negotiate_gzip)


def json_reply(obj, status=200, sleep=0.0) -> Reply:
    return Reply(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                 {"Content-Type": "application/json; charset=utf-8"}, sleep)


def gzip_reply(obj) -> Reply:
    """Server tự nén dù client KHÔNG gửi Accept-Encoding — trường hợp hay gặp."""
    return Reply(200, gzip.compress(json.dumps(obj).encode("utf-8")),
                 {"Content-Type": "application/json",
                  "Content-Encoding": "gzip"})


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:      # im lặng, đừng rác stderr
        pass

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def do_PUT(self):
        self._serve("PUT")

    def do_DELETE(self):
        self._serve("DELETE")

    def _serve(self, method: str) -> None:
        srv = self.server.mock
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        body = self.rfile.read(n) if n else b""
        srv.requests.append((method, self.path, dict(self.headers), body))
        r = srv.take(self.path) or Reply(404, "mock: không có route cho " + self.path)
        if r.sleep:
            time.sleep(r.sleep)
        if r.reset:
            # Gửi header + 1 mẩu rồi RST: client gặp ConnectionResetError /
            # IncompleteRead giữa lúc đọc body, không phải lỗi kết nối sớm.
            self.send_response(200)
            self.send_header("Content-Length", "512")
            self.end_headers()
            try:
                self.wfile.write(b'{"partial":')
                self.wfile.flush()
            except OSError:
                pass
            self.close_connection = True
            try:
                self.connection.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            except OSError:
                pass
            try:
                self.connection.close()
            except OSError:
                pass
            return
        data = r.body
        extra = {}
        if r.negotiate_gzip and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            data = gzip.compress(data)
            extra["Content-Encoding"] = "gzip"
        try:
            status = int(r.status)
        except (TypeError, ValueError):
            status = 500                 # script test gõ sai → 500, đừng nổ trong handler
        self.send_response(status)
        for k, v in r.headers.items():
            self.send_header(k, str(v))
        for k, v in extra.items():
            self.send_header(k, v)
        if r.length != "auto":
            # Content-Length nói dối: ngắn hơn body (client đọc thiếu) hoặc dài
            # hơn (client chờ tới hết timeout). None = bỏ hẳn header.
            if r.length is not None:
                self.send_header("Content-Length", str(r.length))
        else:
            self.send_header("Content-Length", str(len(data)))
        # Đóng sau mỗi phản hồi: keep-alive + ThreadingHTTPServer làm client
        # thỉnh thoảng nhận RemoteDisconnected thay vì mã lỗi ⇒ test chập chờn.
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except OSError:
            pass


class MockServer:
    def __init__(self) -> None:
        self._routes: dict[str, list[Reply]] = {}
        self.requests: list[tuple[str, str, dict, bytes]] = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.mock = self          # type: ignore[attr-defined]
        self.port: int = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    # ---------- cấu hình kịch bản
    def on(self, path: str, *replies: Reply) -> "MockServer":
        self._routes.setdefault(path, []).extend(replies)
        return self

    def take(self, path: str) -> Reply | None:
        queue = self._routes.get(path)
        if not queue:
            return None
        return queue[0] if len(queue) == 1 else queue.pop(0)

    # ---------- quan sát
    def hits(self, path: str) -> list[tuple[str, str, dict, bytes]]:
        return [r for r in self.requests if r[1] == path]

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass


def closed_port() -> int:
    """Cổng vừa mở rồi đóng ⇒ kết nối tới đó bị từ chối (connection refused)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port
