#!/usr/bin/env python3
import argparse
import http.client
import json
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": (ROOT / "static" / "index.html", "text/html; charset=utf-8"),
    "/styles.css": (ROOT / "static" / "styles.css", "text/css; charset=utf-8"),
    "/app.js": (ROOT / "static" / "app.js", "application/javascript; charset=utf-8"),
}
HOP_BY_HOP = {
    "connection", "proxy-connection", "keep-alive", "transfer-encoding", "upgrade",
    "te", "trailer", "expect", "content-length", "host",
}


class RequestError(ValueError):
    pass


def parse_request(raw, scheme_override="https"):
    raw = raw.replace("\r\n", "\n")
    if len(raw) > 200_000:
        raise RequestError("Запрос превышает 200 КБ")
    parts = raw.split("\n\n", 1)
    head = parts[0]
    body = parts[1] if len(parts) == 2 else ""
    lines = head.split("\n")
    try:
        method, target, version = lines[0].strip().split(" ", 2)
    except ValueError as error:
        raise RequestError("Первая строка должна быть вида POST /path HTTP/1.1") from error
    if not version.startswith("HTTP/"):
        raise RequestError("В первой строке отсутствует HTTP version")
    if not method.isalpha() or not method.isupper():
        raise RequestError("Некорректный HTTP method")

    headers = []
    host = None
    for line in lines[1:]:
        if not line.strip():
            continue
        if ":" not in line:
            raise RequestError(f"Некорректный header: {line[:100]}")
        name, value = line.split(":", 1)
        name = name.strip()
        value = value.strip()
        if not name or any(ord(c) < 33 or ord(c) > 126 for c in name):
            raise RequestError("Некорректное имя header")
        if "\r" in value or "\n" in value:
            raise RequestError("Header содержит недопустимый перевод строки")
        if name.lower() == "host":
            host = value
        elif name.lower() not in HOP_BY_HOP:
            headers.append((name, value))

    if scheme_override not in {"https", "http"}:
        raise RequestError("Протокол должен быть HTTP или HTTPS")
    scheme = scheme_override
    if target.startswith(("https://", "http://")):
        parsed = urllib.parse.urlsplit(target)
        scheme = parsed.scheme
        host = parsed.netloc
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
    else:
        path = target if target.startswith("/") else "/" + target
    if not host:
        raise RequestError("Добавьте Host header или абсолютный URL в request line")
    if any(c in host for c in "/#?@"):
        raise RequestError("Некорректный Host")
    host = host.strip()
    hostname = host
    port = 443 if scheme == "https" else 80
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            raise RequestError("Некорректный IPv6 Host")
        hostname = host[1:end]
        remainder = host[end + 1:]
        if remainder.startswith(":"):
            try:
                port = int(remainder[1:])
            except ValueError as error:
                raise RequestError("Некорректный порт") from error
    elif host.count(":") == 1:
        hostname, raw_port = host.rsplit(":", 1)
        try:
            port = int(raw_port)
        except ValueError as error:
            raise RequestError("Некорректный порт") from error
    if not hostname or not 1 <= port <= 65535:
        raise RequestError("Некорректный host/port")
    return {
        "method": method,
        "scheme": scheme,
        "hostname": hostname,
        "port": port,
        "path": path,
        "headers": headers,
        "body": body.encode("utf-8"),
    }


def execute_one(spec, timeout, index, barrier):
    started = time.perf_counter()
    connection = None
    try:
        if spec["scheme"] == "https":
            connection = http.client.HTTPSConnection(spec["hostname"], spec["port"], timeout=timeout)
        else:
            connection = http.client.HTTPConnection(spec["hostname"], spec["port"], timeout=timeout)
        connection.connect()
        barrier.wait(timeout=max(timeout, 10))
        sent = time.perf_counter()
        connection.request(
            spec["method"], spec["path"], body=spec["body"],
            headers={**dict(spec["headers"]), "Accept-Encoding": "identity"},
        )
        response = connection.getresponse()
        payload = response.read(50_000)
        ended = time.perf_counter()
        return {
            "index": index,
            "status": response.status,
            "reason": response.reason,
            "elapsedMs": round((ended - sent) * 1000, 2),
            "totalMs": round((ended - started) * 1000, 2),
            "bytes": len(payload),
            "truncated": len(payload) == 50_000,
            "headers": dict(response.getheaders()),
            "body": payload.decode("utf-8", errors="replace"),
        }
    except Exception as error:
        return {
            "index": index,
            "status": 0,
            "reason": type(error).__name__,
            "elapsedMs": round((time.perf_counter() - started) * 1000, 2),
            "bytes": 0,
            "truncated": False,
            "headers": {},
            "body": str(error),
            "error": True,
        }
    finally:
        if connection:
            connection.close()


def run_race(raw, count, timeout, scheme):
    spec = parse_request(raw, scheme)
    barrier = threading.Barrier(count)
    with ThreadPoolExecutor(max_workers=count) as executor:
        futures = [executor.submit(execute_one, spec, timeout, index + 1, barrier) for index in range(count)]
        results = [future.result() for future in futures]
    return {
        "target": {
            "method": spec["method"],
            "scheme": spec["scheme"],
            "host": spec["hostname"],
            "port": spec["port"],
            "path": spec["path"],
        },
        "count": count,
        "results": results,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "RaceLab/1.0"

    def send_json(self, status, data):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.path != "/api/race":
            return self.send_json(404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 500_000:
                raise RequestError("Некорректный размер запроса")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            count = int(data.get("count", 2))
            timeout = min(max(float(data.get("timeout", 20)), 1), 60)
            if not 2 <= count <= 20:
                raise RequestError("Количество запросов должно быть от 2 до 20")
            result = run_race(str(data["rawRequest"]), count, timeout, str(data.get("scheme", "https")))
            self.send_json(200, result)
        except (RequestError, KeyError, ValueError, json.JSONDecodeError) as error:
            self.send_json(400, {"error": str(error)})
        except Exception as error:
            self.send_json(500, {"error": f"{type(error).__name__}: {error}"})

    def do_GET(self):
        item = STATIC.get(self.path)
        if not item:
            return self.send_json(404, {"error": "Not found"})
        path, content_type = item
        payload = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")


def main():
    parser = argparse.ArgumentParser(description="RaceLab — локальный Burp race client")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"RaceLab: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
