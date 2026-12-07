"""A fake OTLP/HTTP endpoint on loopback for tests: records every request, and can answer slowly
or with an error whose body carries a canary. Registers its port with conftest's network guard."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from conftest import LOOPBACK_PORTS


class FakeOtlp:
    def __init__(self, *, status: int = 200, delay: float = 0.0, body: bytes = b"") -> None:
        self.status, self.delay, self.body = status, delay, body
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.requests.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": data})
                if outer.delay:
                    time.sleep(outer.delay)
                try:
                    self.send_response(outer.status)
                    self.send_header("Content-Type", "application/x-protobuf")
                    self.send_header("Content-Length", str(len(outer.body)))
                    self.end_headers()
                    self.wfile.write(outer.body)
                except OSError:
                    pass  # the exporter gave up waiting

            def log_message(self, *args):  # the server's own access log stays quiet
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        LOOPBACK_PORTS.add(self.port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def host(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def span_names(self) -> list[str]:
        names = []
        for r in self.requests:
            req = ExportTraceServiceRequest()
            req.ParseFromString(r["body"])
            names += [s.name for rs in req.resource_spans for ss in rs.scope_spans for s in ss.spans]
        return names

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def closed_port() -> int:
    """A loopback port nothing listens on: connecting is refused for real."""
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    LOOPBACK_PORTS.add(port)
    return port
