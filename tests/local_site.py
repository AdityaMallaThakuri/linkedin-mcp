"""A small web server on this machine, standing in for the internet in tests."""
import gzip
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Site:
    def __init__(self, tls=None):
        self.routes = {}  # path -> (status, headers, body, delay)
        self.log = []  # (path, started, finished, headers)
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                started = time.monotonic()
                status, headers, body, delay = site.routes.get(self.path, (404, {}, b"missing", 0))
                time.sleep(delay)
                site.log.append((self.path, started, time.monotonic(), {k.lower(): v for k, v in self.headers.items()}))
                try:
                    self.send_response(status)
                    for name, value in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass  # the reader gave up, as some tests intend

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *args: None
        if tls:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, path, body="", status=200, headers=None, delay=0, compress=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        headers = dict(headers or {})
        if compress:
            data, headers["Content-Encoding"] = gzip.compress(data), "gzip"
        self.routes[path] = (status, headers, data, delay)

    def url(self, path="/", scheme="http", host="127.0.0.1"):
        return f"{scheme}://{host}:{self.port}{path}"

    def paths(self):
        return [entry[0] for entry in self.log]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def page(body, head="", title="Example page"):
    return f"<!doctype html><html><head><title>{title}</title>{head}</head><body>{body}</body></html>"


def article(words=60):
    sentence = "Example Corp helps made-up teams plan their work with clear and simple tools. "
    return "<article><h1>About Example Corp</h1>" + f"<p>{sentence}</p>" * max(1, words // 14) + "</article>"
