# Reagis

Reagis is a showcase project for the [Aegis](https://github.com/Sockney89/aegis-dist) programming language: a small, native, type-safe reimplementation of a subset of the Redis command surface with three serving modes (blocking TCP, reactor-driven TCP, and REST/JSON).

**Built with Aegis 0.9.0.** The uplift targets the 0.9.0 toolchain and its language/stdlib surface; install that version (or a compatible newer one) before building.

This is **not** a competitor to Redis and not a drop-in replacement. Redis is an exceptional piece of engineering with decades of work behind it; Reagis exists to demonstrate Aegis capabilities (enums and exhaustive matching, `Result`/`Option`, contracts, traits, closures, modules-by-multi-file compilation, TCP/HTTP stdlib, reactor I/O) in a realistic, non-trivial application. Full credit and respect to the Redis creators and maintainers.

## What the Aegis 0.9.0 uplift changed

- **Five-file structure.** The original single source is split into `protocol`, `engine`, `tcp`, `rest`, and `main`, compiled together with Aegis multi-file compilation. Named `@module` tags are deliberately not used: Aegis 0.9.0 keeps prelude seed types (`StrBuf`, `JsonParser`, `Http`, `Net`, ...) private to the root module, so the project stays in the root module and uses `pub`-free internal types.
- **Errors as values.** Command failures are a `CommandError` enum returned through `Result[Reply, CommandError]`; dispatch uses `?` and exhaustive `match`, and the two wire formats are a `Codec` trait (`RespCodec`, `JsonCodec`).
- **Typed JSON.** REST responses are built as `Json` enum values and serialised by the JSON stdlib instead of hand-escaped strings; REST request parsing handles `Json::Str`, `Int`, `Num`, `Bool`, and `Null`.
- **StrBuf API.** RESP encoding uses the 0.9.0 `StrBuf { handle: 0 }` builder.
- **Contracts and safe access.** `Args` validates arity once and then relies on a `requires` contract for indexing; user input is never put behind an aborting contract.
- **Map/List upgrades.** `Map.get`/`get_or`/`keys`/`values`/entry iteration, `List.slice`/`reverse`/`sort` with `Int` comparators, and string interpolation/raw strings replace older manual loops.
- **Correct sorted sets.** `ZRANGE` now actually sorts (the old `Bool` comparator silently did not sort in 0.9.0), supports `start`/`stop` (including negatives), and `WITHSCORES`.
- **Richer command set.** 65 commands, including `MSET`/`MGET`, `GETSET`/`GETDEL`/`SETNX`, `INCRBY`/`DECRBY`, `LPUSHX`/`RPUSHX`/`LTRIM`, `SPOP`/`SRANDMEMBER`/`SUNION`, `HKEYS`/`HVALS`/`HEXISTS`/`HMGET`/`HINCRBY`, `ZREVRANGE`/`ZRANK`/`ZCARD`/`ZREM`/`ZINCRBY`/`ZCOUNT`, `KEYS`, `RANDOMKEY`, `RENAME`, and `INFO`.
- **Reactor serving.** `tcp-async` drives connections through `watch_listener`/`watch_conn`, with per-connection buffering and a shared in-memory store.
- **Native tests.** An Aegis test harness exercises the engine directly, alongside the Python integration client.

## Features

- Three serving modes selected by argument: `tcp` (blocking, lowest latency), `tcp-async` (Aegis I/O reactor), `rest` (HTTP/JSON).
- Type-safe value engine using an `RValue` enum: strings, lists, sets, hashes, JSON, sorted sets.
- Command dispatch with strict argument counts and key validation to resist injection.
- RESP-like TCP responses and typed JSON responses for REST.
- Performance-conscious implementation: `StrBuf` builders, O(n) list pushes, integer sort comparators, persistent-connection benchmarks.

## Supported commands

Strings: `PING`, `ECHO`, `SET`, `SETNX`, `GET`, `GETSET`, `GETDEL`, `MSET`, `MGET`, `DEL`, `EXISTS`, `INCR`, `DECR`, `INCRBY`, `DECRBY`, `APPEND`, `STRLEN`

Lists: `LPUSH`, `RPUSH`, `LPUSHX`, `RPUSHX`, `LPOP`, `RPOP`, `LLEN`, `LRANGE`, `LINDEX`, `LTRIM`

Sets: `SADD`, `SREM`, `SMEMBERS`, `SCARD`, `SISMEMBER`, `SPOP`, `SRANDMEMBER`, `SUNION`

Hashes: `HSET`, `HGET`, `HDEL`, `HGETALL`, `HLEN`, `HKEYS`, `HVALS`, `HEXISTS`, `HMGET`, `HINCRBY`

JSON: `JSON.SET`, `JSON.GET`, `JSON.DEL`, `JSON.TYPE`

Sorted sets: `ZADD`, `ZSCORE`, `ZRANGE`, `ZREVRANGE`, `ZRANK`, `ZCARD`, `ZREM`, `ZINCRBY`, `ZCOUNT`

Utility: `TYPE`, `DBSIZE`, `KEYS`, `RANDOMKEY`, `RENAME`, `INFO`, `FLUSHALL`

## Requirements

Install Aegis from the official distribution repository:

- Repository: https://github.com/Sockney89/aegis-dist
- This uplift was built and verified with **Aegis 0.9.0**. Follow the install instructions published there (Windows x64 and Linux x86_64); the toolchain provides `aegis` and `aegis-mcp`.

A C compiler compatible with clang is required for the final link step (`AEGIS_CC`).

## Build

From the project root:

```powershell
aegis build
```

`aegis.toml` names the sources (`src/**/*.aegis`) and the entry point (`App::main`), producing `reagis.exe` (Windows) or `reagis` (Linux).

Without the manifest:

```powershell
aegis src\*.aegis --main App::main --emit-exe reagis
```

## Usage

```text
reagis [tcp|tcp-async|rest] [port]
```

- `tcp` is the default; port defaults to `6380`.
- `tcp-async` uses the reactor; port defaults to `6380`.
- `rest` port defaults to `8080`.

Examples:

```powershell
.\reagis.exe tcp 6399
.\reagis.exe tcp-async 6399
.\reagis.exe rest 8099
```

TCP protocol (one command per line; double quotes group arguments and `\` escapes inside them):

```text
SET foo bar
GET foo
LPUSH mylist a b c
LRANGE mylist 0 -1
```

REST API:

```text
POST /command   {"cmd":"SET","args":["foo","bar"]}
GET  /get?key=foo
GET  /health
GET  /
```

JSON replies are `{"ok":true,"type":"bulk","value":"bar"}` on success and `{"ok":false,"error":"..."}` on a command error. `HGETALL` and `INFO` return objects under `value`.

## Test application

Two suites are included:

```powershell
# Python integration client (persistent connection, metrics)
python tests\test_reagis.py --mode tcp --port 6399
python tests\test_reagis.py --mode rest --port 8099

# Native engine tests
cd tests
aegis build
.\engine_tests.exe
```

The Python client reuses one TCP/HTTP connection so its latency numbers measure the server, not per-request connect cost. The same TCP client runs against `tcp-async` (`--mode tcp-async`); in that mode it also checks a second concurrent connection.

## Measured performance

Environment: local Windows machine, Aegis 0.9.0, single client on a persistent connection. Median values are more representative than averages.

- Blocking TCP (106 checks): median ~0.021 ms, p95 ~0.034 ms, max ~0.2 ms.
- REST via `serve_inline` (30 requests): median ~0.088 ms, p95 ~1.4 ms (first request warms up), max ~2.8 ms.
- Reactor TCP (107 checks): median ~15.8 ms.

The reactor figure is the Aegis runtime event loop's wake latency on this Windows host (~15.6 ms per tick), not Reagis dispatch cost; that is why `tcp` remains the default and `tcp-async` is opt-in. The reactor suite also checks a second concurrent connection, which the blocking loop deliberately cannot serve. Per-connection timings are not reported because Windows loopback connect itself intermittently costs ~15 ms (reproduced against a plain Python server too).

These numbers are a showcase of Aegis throughput on a small workload, not a benchmark against Redis. Redis remains substantially faster and far more complete.

## Project layout

```text
aegis.toml           # Aegis project manifest
src/protocol.aegis   # RValue, Reply, CommandError, Codec/RespCodec/JsonCodec
src/engine.aegis     # Args, ReagisEngine, command dispatch
src/tcp.aegis        # blocking TCP loop + reactor TCP loop
src/rest.aegis       # HTTP/JSON handler
src/main.aegis      # CLI and mode selection
tests/test_reagis.py # Python integration client with metrics
tests/engine_tests.aegis # native engine tests
tests/aegis.toml     # manifest for the native test executable
.gitignore           # ignores build artifacts
```

## Deliberate limits

In-memory only, single process, no persistence, expiry, authentication, replication, transactions, pub/sub, or TLS. REST uses `serve_inline` because the supervised `serve` runs isolated worker processes with separate stores. Blocking `tcp` handles one connection at a time; `tcp-async` handles many but pays the runtime event-loop tick.
