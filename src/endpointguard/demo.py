import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep

from .config import Endpoint, Freshness


@dataclass
class DemoState:
    changed: bool = False
    flaky_calls: int = 0


@contextmanager
def server() -> Iterator[tuple[DemoState, tuple[str, int]]]:
    state = DemoState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            status = 200
            payload: object = {"ok": True}
            match self.path:
                case "/healthy":
                    pass
                case "/slow":
                    sleep(0.18)
                case "/broken":
                    payload = {"ok": "yes"}
                case "/stale":
                    payload = {"updated_at": "2000-01-01T00:00:00Z"}
                case "/error":
                    status = 500
                case "/flaky":
                    state.flaky_calls += 1
                    status = 503 if state.flaky_calls == 1 else 200
                case "/drift":
                    payload = (
                        {"items": [{"id": "one", "label": "new"}]}
                        if state.changed
                        else {"items": [{"id": 1}]}
                    )
                case _:
                    status = 404
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield state, ("127.0.0.1", httpd.server_port)
        finally:
            httpd.shutdown()
            thread.join()


def endpoints(origin: tuple[str, int]) -> list[Endpoint]:
    base = f"http://{origin[0]}:{origin[1]}"
    schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
    return [
        Endpoint("Healthy", base + "/healthy", schema=schema, required_headers=("content-type",)),
        Endpoint("Slow", base + "/slow", samples=3, latency_limit_ms=75),
        Endpoint(
            "Broken contract", base + "/broken", schema=schema, report_fields=frozenset({"ok"})
        ),
        Endpoint(
            "Stale timestamp",
            base + "/stale",
            freshness=Freshness("/updated_at", 300),
            report_fields=frozenset({"updated_at"}),
        ),
        Endpoint("HTTP error", base + "/error"),
        Endpoint("Flaky", base + "/flaky", retries=1),
        Endpoint(
            "Schema drift", base + "/drift", report_fields=frozenset({"items", "id", "label"})
        ),
    ]
