"""Integration tests and latency metrics for Reagis.

TCP tests reuse one connection and speak the RESP-like protocol directly;
REST tests reuse one HTTP connection. That keeps the measured latency on the
server instead of on per-request TCP connect cost (which is noisy on Windows).
"""

import argparse
import http.client
import json
import socket
import statistics
import time


def read_resp(f):
    line = f.readline()
    if not line:
        raise EOFError("connection closed")
    line = line.decode().rstrip("\r\n")
    if not line:
        return ""
    kind, rest = line[0], line[1:]
    if kind == "+":
        return rest
    if kind == "-":
        return "-" + rest
    if kind == ":":
        return int(rest)
    if kind == "$":
        n = int(rest)
        if n < 0:
            return None
        data = f.read(n)
        f.read(2)
        return data.decode()
    if kind == "*":
        n = int(rest)
        if n < 0:
            return None
        return [read_resp(f) for _ in range(n)]
    return line


class TcpClient:
    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(5)
        self.f = self.sock.makefile("rb")

    def send(self, line):
        self.sock.sendall((line + "\r\n").encode())

    def read(self):
        return read_resp(self.f)

    def cmd(self, line):
        t0 = time.perf_counter()
        self.send(line)
        reply = self.read()
        ms = (time.perf_counter() - t0) * 1000.0
        return reply, ms

    def close(self):
        try:
            self.f.close()
            self.sock.close()
        except OSError:
            pass


class RestClient:
    def __init__(self, host, port):
        self.conn = http.client.HTTPConnection(host, port, timeout=5)

    def request(self, method, path, payload=None):
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload)
            headers["Content-Type"] = "application/json"
        t0 = time.perf_counter()
        self.conn.request(method, path, body=body, headers=headers)
        resp = self.conn.getresponse()
        data = resp.read().decode()
        ms = (time.perf_counter() - t0) * 1000.0
        return resp.status, data, ms

    def cmd(self, payload):
        return self.request("POST", "/command", payload)

    def close(self):
        self.conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["tcp", "rest"], default="tcp")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6380)
    args = ap.parse_args()

    latencies = []
    results = []

    def record(name, ok, ms, detail=""):
        latencies.append(ms)
        results.append((name, ok, ms, detail))
        print(f"{name:24} ok={ok!s:5} {ms:8.3f} ms {detail}")

    if args.mode == "tcp":
        c = TcpClient(args.host, args.port)
        try:
            def t(name, line, want=None):
                reply, ms = c.cmd(line)
                if callable(want):
                    ok = want(reply)
                elif want is None:
                    ok = not (isinstance(reply, str) and reply.startswith("-"))
                else:
                    ok = reply == want
                record(name, ok, ms, repr(reply))
                return reply

            t("FLUSHALL", "FLUSHALL", "OK")
            t("SET", "SET foo bar", "OK")
            t("GET", "GET foo", "bar")
            t("EXISTS", "EXISTS foo", 1)
            t("INCR", "INCR counter", 1)
            t("INCR2", "INCR counter", 2)
            t("APPEND", "APPEND foo baz", 6)
            t("STRLEN", "STRLEN foo", 6)
            t("MSET", "MSET m1 a m2 b", "OK")
            t("MGET", "MGET m1 m2 z", ["a", "b", ""])

            t("RPUSH", "RPUSH mylist a b c", 3)
            t("LLEN", "LLEN mylist", 3)
            t("LPOP", "LPOP mylist", "a")
            t("LRANGE", "LRANGE mylist 0 -1", ["b", "c"])
            t("LTRIM", "LTRIM mylist 0 0", "OK")
            t("LPUSHX", "LPUSHX mylist x", 2)

            t("SADD", "SADD myset x y x", 2)
            t("SCARD", "SCARD myset", 2)
            t("SISMEMBER", "SISMEMBER myset x", 1)
            t("SREM", "SREM myset y", 1)
            t("SUNION", "SUNION myset myset", lambda r: isinstance(r, list) and len(r) == 1)
            t("SPOP", "SPOP myset", lambda r: r is None or isinstance(r, str))

            t("HSET", "HSET myhash f v g w", 2)
            t("HGET", "HGET myhash f", "v")
            t("HLEN", "HLEN myhash", 2)
            t("HEXISTS", "HEXISTS myhash g", 1)
            t("HINCRBY", "HINCRBY myhash n 4", 4)
            t("HMGET", "HMGET myhash f n z", ["v", "4", ""])
            t("HGETALL", "HGETALL myhash", lambda r: isinstance(r, list) and len(r) == 6)

            t("JSON.SET", 'JSON.SET myjson "{\\"a\\":1}"', "OK")
            t("JSON.GET", "JSON.GET myjson", '{"a":1}')
            t("JSON.TYPE", "JSON.TYPE myjson", "obj")

            t("ZADD", "ZADD z 2 b", 1)
            t("ZADD2", "ZADD z 1 a 3 c", 2)
            t("ZRANGE", "ZRANGE z 0 -1", ["a", "b", "c"])
            t("ZRANGE SCORES", "ZRANGE z 0 -1 WITHSCORES", ["a", "1", "b", "2", "c", "3"])
            t("ZREVRANGE", "ZREVRANGE z 0 1", ["c", "b"])
            t("ZRANK", "ZRANK z b", 1)
            t("ZSCORE", "ZSCORE z a", "1")
            t("ZCOUNT", "ZCOUNT z 2 3", 2)
            t("ZINCRBY", "ZINCRBY z 2 a", "3")
            t("ZREM", "ZREM z c", 1)
            t("ZCARD", "ZCARD z", 2)

            t("TYPE", "TYPE foo", "string")
            t("KEYS", "KEYS my*", lambda r: isinstance(r, list) and "mylist" in r and "myjson" in r)
            t("RANDOMKEY", "RANDOMKEY", lambda r: isinstance(r, str))
            t("RENAME", "RENAME foo foo2", "OK")
            t("RENAME GET", "GET foo2", "barbaz")
            t("INFO", "INFO", lambda r: isinstance(r, list) and "aegis_version" in r and "0.9.0" in r)

            t("INJECT_KEY", "SET bad-key! value", lambda r: r.startswith("-"))
            t("WRONGTYPE", "LPUSH foo2 x", lambda r: r.startswith("-"))
            t("ARITY", "GET", lambda r: r.startswith("-"))
            t("UNKNOWN", "NOPE", lambda r: r.startswith("-"))
            t("INJECT_CMD", 'SET safe "bar"; FLUSHALL', lambda r: r.startswith("-"))

            # Pipelining: one write, three replies.
            t0 = time.perf_counter()
            c.send("PING")
            c.send("SET pipe 1")
            c.send("GET pipe")
            replies = [c.read(), c.read(), c.read()]
            record("PIPELINE", replies == ["PONG", "OK", "1"], (time.perf_counter() - t0) * 1000.0, repr(replies))

            # Partial line across two writes.
            c.sock.sendall(b"PI")
            c.sock.sendall(b"NG\r\n")
            record("PARTIAL LINE", c.read() == "PONG", 0.0, "PONG")
        finally:
            c.close()
    else:
        c = RestClient(args.host, args.port)
        try:
            def r(name, payload, ok):
                status, body, ms = c.cmd(payload)
                record(name, ok(status, body), ms, body)
                return body

            r("FLUSHALL", {"cmd": "FLUSHALL"}, lambda s, b: "OK" in b)
            r("SET", {"cmd": "SET", "args": ["foo", "bar"]}, lambda s, b: "OK" in b)
            r("GET", {"cmd": "GET", "args": ["foo"]}, lambda s, b: "bar" in b)
            r("INCR", {"cmd": "INCR", "args": ["counter"]}, lambda s, b: '"value":1' in b)
            r("LPUSH", {"cmd": "LPUSH", "args": ["mylist", "a", "b", "c"]}, lambda s, b: '"value":3' in b)
            r("LRANGE", {"cmd": "LRANGE", "args": ["mylist", "0", "-1"]}, lambda s, b: "a" in b and "c" in b)
            r("JSON.SET", {"cmd": "JSON.SET", "args": ["myjson", '{"a":1}']}, lambda s, b: "OK" in b)
            r("JSON.GET", {"cmd": "JSON.GET", "args": ["myjson"]}, lambda s, b: "a" in b)
            r("PING", {"cmd": "PING"}, lambda s, b: "PONG" in b)
            r("INJECT_KEY", {"cmd": "SET", "args": ["bad-key!", "v"]}, lambda s, b: '"ok":false' in b)
            r("BAD JSON", {"not": "a command"}, lambda s, b: s == 400)

            status, body, ms = c.request("GET", "/get?key=foo")
            record("GET /get", status == 200 and "bar" in body, ms, body)

            status, body, ms = c.request("GET", "/health")
            record("HEALTH", status == 200 and "ok" in body, ms, body)

            status, body, ms = c.request("GET", "/")
            record("ROOT", status == 200 and "reagis" in body, ms, body)

            status, body, ms = c.request("GET", "/nope")
            record("404", status == 404, ms, body)
        finally:
            c.close()

    print("\n--- METRICS ---")
    print(f"commands: {len(latencies)}")
    print(f"min: {min(latencies):.3f} ms")
    print(f"max: {max(latencies):.3f} ms")
    print(f"avg: {statistics.mean(latencies):.3f} ms")
    print(f"median: {statistics.median(latencies):.3f} ms")
    if len(latencies) >= 2:
        print(f"p95: {statistics.quantiles(latencies, n=20)[18]:.3f} ms")
    failed = [r for r in results if not r[1]]
    print(f"failed: {len(failed)}")
    for r in failed:
        print("  FAIL", r[0], r[3])
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
