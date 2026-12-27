"""Integration tests and latency metrics for Reagis.

TCP tests reuse one connection and speak the RESP-like protocol directly;
REST tests reuse one HTTP connection. That keeps the measured latency on the
server instead of on per-request TCP connect cost (which is noisy on Windows).

Run against a server started in the matching mode, e.g.:
    reagis.exe tcp 6399
    python tests/test_reagis.py --mode tcp --port 6399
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


def flat_to_dict(items):
    d = {}
    if not isinstance(items, list):
        return d
    i = 0
    while i + 1 < len(items):
        d[items[i]] = items[i + 1]
        i += 2
    return d


def short(value, limit=120):
    text = str(value)
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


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

    def raw(self, body):
        t0 = time.perf_counter()
        self.conn.request(
            "POST", "/command", body=body, headers={"Content-Type": "application/json"}
        )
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
    ap.add_argument("--mode", choices=["tcp", "tcp-async", "rest"], default="tcp")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6380)
    args = ap.parse_args()

    latencies = []
    results = []

    def record(name, ok, ms, detail="", metric=True):
        if metric:
            latencies.append(ms)
        results.append((name, ok, ms, detail))
        print(f"{name:24} ok={ok!s:5} {ms:8.3f} ms {short(detail)}")

    if args.mode != "rest":
        c = TcpClient(args.host, args.port)
        try:
            def t(name, line, want=None, metric=True):
                reply, ms = c.cmd(line)
                if callable(want):
                    try:
                        ok = want(reply)
                    except Exception as exc:  # a bad reply shape, not a crash
                        ok = False
                        reply = f"{reply!r} [predicate error: {exc}]"
                elif want is None:
                    ok = not (isinstance(reply, str) and reply.startswith("-"))
                else:
                    ok = reply == want
                record(name, ok, ms, repr(reply), metric)
                return reply

            t("FLUSHALL", "FLUSHALL", "OK")
            t("PING", "PING", "PONG")
            t("ECHO", "ECHO hi", "hi")
            t("SET", "SET foo bar", "OK")
            t("GET", "GET foo", "bar")
            t("EXISTS", "EXISTS foo", 1)
            t("SETNX NEW", "SETNX sn x", 1)
            t("SETNX OLD", "SETNX sn y", 0)
            t("SETNX GET", "GET sn", "x")
            t("GETSET", "GETSET gs one", None)
            t("GETSET 2", "GETSET gs two", "one")
            t("GETSET GET", "GET gs", "two")
            t("GETDEL", "GETDEL gs", "two")
            t("GETDEL GONE", "GET gs", None)
            t("INCR", "INCR counter", 1)
            t("INCR2", "INCR counter", 2)
            t("INCRBY", "INCRBY counter 5", 7)
            t("DECRBY", "DECRBY counter 3", 4)
            t("DECR", "DECR counter", 3)
            t("APPEND", "APPEND foo baz", 6)
            t("STRLEN", "STRLEN foo", 6)
            t("MSET", "MSET m1 a m2 b", "OK")
            t("MGET", "MGET m1 m2 z", ["a", "b", ""])

            # Multi-key writes validate every key before mutating anything.
            t("MSET ATOMIC ERR", "MSET atomic1 1 bad! 2", lambda r: r.startswith("-"))
            t("MSET ATOMIC CLEAN", "GET atomic1", None)

            # Quoting and escaping in the line tokenizer.
            t("QUOTED SET", 'SET q "hello world"', "OK")
            t("QUOTED GET", "GET q", "hello world")
            t("ESCAPED SET", r'SET esc "a\"b"', "OK")
            t("ESCAPED GET", "GET esc", 'a"b')

            t("RPUSH", "RPUSH mylist a b c", 3)
            t("LLEN", "LLEN mylist", 3)
            t("LPOP", "LPOP mylist", "a")
            t("LRANGE", "LRANGE mylist 0 -1", ["b", "c"])
            t("LINDEX", "LINDEX mylist 1", "c")
            t("LINDEX OOB", "LINDEX mylist 9", None)
            t("LTRIM", "LTRIM mylist 0 0", "OK")
            t("LPUSHX", "LPUSHX mylist x", 2)
            t("RPUSHX MISS", "RPUSHX nolist x", 0)
            t("RPUSH RPOP", "RPUSH rl a b", 2)
            t("RPOP", "RPOP rl", "b")

            t("SADD", "SADD myset x y x", 2)
            t("SCARD", "SCARD myset", 2)
            t("SISMEMBER", "SISMEMBER myset x", 1)
            t("SREM", "SREM myset y", 1)
            t("SMEMBERS", "SMEMBERS myset", ["x"])
            t("SUNION", "SUNION myset myset", lambda r: sorted(r) == ["x"])
            t("SPOP", "SPOP myset", "x")
            t("SPOP CARD", "SCARD myset", 0)

            t("HSET", "HSET myhash f v g w", 2)
            t("HSET UPDATE", "HSET myhash f v2", 0)
            t("HGET", "HGET myhash f", "v2")
            t("HLEN", "HLEN myhash", 2)
            t("HEXISTS", "HEXISTS myhash g", 1)
            t("HINCRBY", "HINCRBY myhash n 4", 4)
            t("HMGET", "HMGET myhash f n z", ["v2", "4", ""])
            t("HGETALL", "HGETALL myhash", lambda r: flat_to_dict(r) == {"f": "v2", "g": "w", "n": "4"})
            t("HKEYS", "HKEYS myhash", lambda r: sorted(r) == ["f", "g", "n"])
            t("HVALS", "HVALS myhash", lambda r: sorted(r) == ["4", "v2", "w"])

            t("JSON.SET", 'JSON.SET myjson "{\\"a\\":1}"', "OK")
            t("JSON.GET", "JSON.GET myjson", '{"a":1}')
            t("JSON.TYPE", "JSON.TYPE myjson", "obj")
            t("TYPE JSON", "TYPE myjson", "json")
            t("JSON.DEL", "JSON.DEL myjson", 1)
            t("JSON.DEL GONE", "GET myjson", None)

            t("ZADD", "ZADD z 2 b", 1)
            t("ZADD2", "ZADD z 1 a 3 c", 2)
            t("ZRANGE", "ZRANGE z 0 -1", ["a", "b", "c"])
            t("ZRANGE SCORES", "ZRANGE z 0 -1 WITHSCORES", ["a", "1", "b", "2", "c", "3"])
            t("ZREVRANGE", "ZREVRANGE z 0 1", ["c", "b"])
            t("ZRANK", "ZRANK z b", 1)
            t("ZRANK MISS", "ZRANK z nope", None)
            t("ZSCORE", "ZSCORE z a", "1")
            t("ZCOUNT", "ZCOUNT z 2 3", 2)
            t("ZCOUNT INF", "ZCOUNT z -inf +inf", 3)
            t("ZINCRBY", "ZINCRBY z 2 a", "3")
            t("ZRANGE RESORT", "ZRANGE z 0 -1", ["b", "a", "c"])
            t("ZREM", "ZREM z c", 1)
            t("ZCARD", "ZCARD z", 2)

            t("TYPE STRING", "TYPE foo", "string")
            t("TYPE LIST", "TYPE mylist", "list")
            t("TYPE HASH", "TYPE myhash", "hash")
            t("TYPE ZSET", "TYPE z", "zset")

            t("RENAME", "RENAME foo foo2", "OK")
            t("RENAME GET", "GET foo2", "barbaz")
            t("RENAME OLD", "EXISTS foo", 0)
            t("KEYS", "KEYS my*", lambda r: isinstance(r, list) and "mylist" in r and "myhash" in r)
            keys = t("KEYS ALL", "KEYS *", lambda r: isinstance(r, list) and len(r) > 0)
            random_key = t("RANDOMKEY", "RANDOMKEY", lambda r: isinstance(r, str))
            record("RANDOMKEY MEMBER", random_key in keys, 0.0, repr(random_key), metric=False)
            dbsize = t("DBSIZE", "DBSIZE")
            record("DBSIZE MATCH", dbsize == len(keys), 0.0, f"{dbsize} vs {len(keys)}", metric=False)
            info = t("INFO", "INFO", lambda r: isinstance(r, list))
            info_map = flat_to_dict(info)
            record(
                "INFO FIELDS",
                info_map.get("aegis_version") == "0.9.0" and "commands_total" in info_map,
                0.0,
                "aegis_version=" + str(info_map.get("aegis_version")),
                metric=False,
            )

            t("INJECT_KEY", "SET bad-key! value", lambda r: r.startswith("-"))
            t("WRONGTYPE GET", "GET mylist", lambda r: r.startswith("-"))
            t("WRONGTYPE HGET", "HGET mylist f", lambda r: r.startswith("-"))
            t("WRONGTYPE SADD", "SADD foo2 x", lambda r: r.startswith("-"))
            t("ARITY HSET", "HSET myhash onlyfield", lambda r: r.startswith("-"))
            t("ARITY ZADD", "ZADD z 1", lambda r: r.startswith("-"))
            t("ARITY ZRANGE", "ZRANGE z", lambda r: r.startswith("-"))
            t("UNKNOWN", "NOPE", lambda r: r.startswith("-"))
            t("INJECT_CMD", 'SET safe "bar"; FLUSHALL', lambda r: r.startswith("-"))

            # An empty line is ignored without desynchronising the protocol.
            t0 = time.perf_counter()
            c.send("")
            c.send("PING")
            reply = c.read()
            record("BLANK LINE", reply == "PONG", (time.perf_counter() - t0) * 1000.0, repr(reply))

            # A command longer than one recv window exercises buffer growth.
            big = "x" * 5000
            t("BIG SET", "SET big " + big, "OK")
            t("BIG STRLEN", "STRLEN big", 5000)
            t("BIG GET", "GET big", lambda r: r == big)

            t("UTF8 SET", "SET utf héllo", "OK")
            t("UTF8 GET", "GET utf", "héllo")

            # Pipelining: one write, three replies.
            t0 = time.perf_counter()
            c.send("PING")
            c.send("SET pipe 1")
            c.send("GET pipe")
            replies = [c.read(), c.read(), c.read()]
            record(
                "PIPELINE",
                replies == ["PONG", "OK", "1"],
                (time.perf_counter() - t0) * 1000.0,
                repr(replies),
                metric=False,
            )

            # A partial trailing line stays buffered until the rest arrives.
            c.sock.sendall(b"PING\nSET pv 7\nGET")
            r1 = c.read()
            r2 = c.read()
            c.sock.sendall(b" pv\n")
            r3 = c.read()
            record("PIPELINE PARTIAL", [r1, r2, r3] == ["PONG", "OK", "7"], 0.0, repr([r1, r2, r3]), metric=False)

            # Only the reactor can serve a second connection while the first
            # is still open; the blocking loop deliberately cannot.
            if args.mode == "tcp-async":
                c2 = TcpClient(args.host, args.port)
                t0 = time.perf_counter()
                c2.send("PING")
                reply = c2.read()
                record("CONCURRENT CONN", reply == "PONG", (time.perf_counter() - t0) * 1000.0, repr(reply))
                c2.close()

            # The store survives when the client reconnects.
            c.close()
            c2 = TcpClient(args.host, args.port)
            reply, ms = c2.cmd("GET foo2")
            record("RECONNECT GET", reply == "barbaz", ms, repr(reply))
            c2.close()
        finally:
            c.close()
    else:
        c = RestClient(args.host, args.port)
        try:
            def r(name, payload, ok):
                status, body, ms = c.cmd(payload)
                try:
                    passed = ok(status, body)
                except Exception as exc:  # a bad reply shape, not a crash
                    passed = False
                    body += f" [check error: {exc}]"
                record(name, passed, ms, body)
                return body

            def value(body):
                try:
                    return json.loads(body).get("value")
                except json.JSONDecodeError:
                    return None

            r("FLUSHALL", {"cmd": "FLUSHALL"}, lambda s, b: "OK" in b)
            r("SET", {"cmd": "SET", "args": ["foo", "bar"]}, lambda s, b: "OK" in b)
            r("GET", {"cmd": "GET", "args": ["foo"]}, lambda s, b: "bar" in b)
            r("INCR", {"cmd": "INCR", "args": ["counter"]}, lambda s, b: '"value":1' in b)
            r("INCRBY NUMBER", {"cmd": "INCRBY", "args": ["counter", 5]}, lambda s, b: value(b) == 6)
            r("SET BOOL", {"cmd": "SET", "args": ["flag", True]}, lambda s, b: "OK" in b)
            r("GET BOOL", {"cmd": "GET", "args": ["flag"]}, lambda s, b: value(b) == "true")
            r("SET NULL", {"cmd": "SET", "args": ["nullv", None]}, lambda s, b: "OK" in b)
            r("GET NULL", {"cmd": "GET", "args": ["nullv"]}, lambda s, b: value(b) == "")
            r("LPUSH", {"cmd": "LPUSH", "args": ["mylist", "a", "b", "c"]}, lambda s, b: '"value":3' in b)
            r("LRANGE", {"cmd": "LRANGE", "args": ["mylist", "0", "-1"]}, lambda s, b: value(b) == ["c", "b", "a"])
            r("HSET", {"cmd": "HSET", "args": ["rh", "f", "v"]}, lambda s, b: value(b) == 1)
            r("HGETALL", {"cmd": "HGETALL", "args": ["rh"]}, lambda s, b: value(b) == {"f": "v"})
            r("JSON.SET", {"cmd": "JSON.SET", "args": ["myjson", '{"a":1}']}, lambda s, b: "OK" in b)
            r("JSON.GET", {"cmd": "JSON.GET", "args": ["myjson"]}, lambda s, b: "a" in b)
            r("ZADD", {"cmd": "ZADD", "args": ["z", "2", "b", "1", "a"]}, lambda s, b: value(b) == 2)
            r("ZRANGE", {"cmd": "ZRANGE", "args": ["z", "0", "-1"]}, lambda s, b: value(b) == ["a", "b"])
            r("PING", {"cmd": "PING"}, lambda s, b: "PONG" in b)
            r("ECHO", {"cmd": "ECHO", "args": ["hi"]}, lambda s, b: value(b) == "hi")
            r("ARRAY FORM", ["PING"], lambda s, b: "PONG" in b)
            r("INJECT_KEY", {"cmd": "SET", "args": ["bad-key!", "v"]}, lambda s, b: '"ok":false' in b)
            r("WRONGTYPE", {"cmd": "LPUSH", "args": ["foo", "x"]}, lambda s, b: s == 200 and '"ok":false' in b)
            r("BAD COMMAND", {"not": "a command"}, lambda s, b: s == 400)
            r("INFO", {"cmd": "INFO"}, lambda s, b: json.loads(b)["value"]["aegis_version"] == "0.9.0")

            status, body, ms = c.raw("{bad")
            record("MALFORMED JSON", status == 400, ms, body)

            status, body, ms = c.request("GET", "/get?key=foo")
            record("GET /get", status == 200 and "bar" in body, ms, body)

            status, body, ms = c.request("GET", "/get?key=missing")
            record("GET /get MISS", status == 200 and '"nil"' in body, ms, body)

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
