#!/usr/bin/env python3
"""Measure how many simulated agents one disposable board can carry.

    python tools/swarm_bench.py --agents 10,30,60,100 --out report.json

Each level starts a fresh board (own data home, state directory and socket under a short
temporary directory), joins N agents through the real CLI, gives every agent a task, and
starts N long-polling listeners that use the real client. A burst round has every agent ask
its neighbour a question (the neighbour answers) while the lead posts on every agent's task.
Nothing touches ~/.agent-board or any running board, and no model is called.

Worker mode (`--worker`) is internal: one process runs a slice of the agents' listeners.
"""
# ruff: noqa: S603, S607, S108, PLW1510, SIM115
# A load-test tool: it launches fixed argv lists (no shell), uses a short /tmp path because the
# Unix socket path limit is about 104 bytes, and does not need check= on its probe commands.
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

_SRC = Path(__file__).resolve().parents[1] / "src"
if (_SRC / "agent_board").is_dir():
    sys.path.insert(0, str(_SRC))  # measure this checkout, not whichever copy is installed

_MAIN = "import sys;from agent_board.cli import main;sys.exit(main())"
_DROP_PREFIXES = ("BOARD_", "CLAUDE", "CODEX_", "CURSOR_")
_WARM = 5.0


def _src_root() -> str:
    import agent_board

    return str(Path(agent_board.__file__).resolve().parents[1])


def _clean_env(scratch: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(_DROP_PREFIXES)}
    env.update(BOARD_HOME=str(scratch / "home"), BOARD_STATE=str(scratch / "st"),
               PYTHONPATH=_src_root(), HOME=str(scratch / "tool-home"))
    env.update(extra or {})
    return env


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def _stats(values: list[float]) -> dict[str, float | int | None]:
    return {"n": len(values), "p50": _pct(values, 0.5), "p95": _pct(values, 0.95), "max": max(values, default=None)}


# --------------------------------------------------------------------------- worker

def _worker() -> None:
    from agent_board.client import Client
    from agent_board.errors import BoardError, TooManyWaiters
    from agent_board.paths import Paths

    cfg = json.load(sys.stdin)
    paths = Paths()

    class Counting(Client):
        refusals = 0
        first_refusal: float | None = None

        def _request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            try:
                return super()._request(*args, **kwargs)
            except TooManyWaiters:
                type(self).refusals = self.refusals + 1
                if self.first_refusal is None:
                    self.first_refusal = time.time()
                raise

    state: dict[int, dict] = {}
    stop = threading.Event()
    agents = cfg["agents"]

    def listen(agent: dict, client: Counting, rec: dict) -> None:
        while not stop.is_set():
            try:
                page = client.request("POST", "/wait", timeout=30, mode="all", show_once=True)
            except BoardError as error:
                rec["errors"].append(error.code)
                time.sleep(0.5)
                continue
            except Exception as error:  # record any transport failure and keep listening
                rec["errors"].append(type(error).__name__)
                time.sleep(0.5)
                continue
            if page.get("replaced"):
                rec["errors"].append("replaced")
                return
            now = time.time()
            entries = page.get("entries") or []
            for event in entries:
                rec["recv"].append([event["id"], event["type"], now])
                if event["type"] == "question.ask" and event.get("data", {}).get("target") == agent["name"]:
                    rec["answer_attempts"] += 1
                    try:
                        answer = client.request("POST", f"/questions/{event['data']['question_id']}/answer", text="ok")
                        rec["answers"].append([event["id"], answer.get("id"), event["author"], time.time()])
                    except BoardError as error:
                        rec["errors"].append("answer:" + error.code)
            if entries:
                try:
                    client.request("POST", "/ack", event_ids=[event["id"] for event in entries][:50])
                except BoardError as error:
                    rec["errors"].append("ack:" + error.code)

    def send(agent: dict, client: Counting, rec: dict) -> None:
        for round_no in range(cfg["rounds"]):
            at = cfg["t_start"] + cfg["warm"] + round_no * cfg["gap"] + cfg["spread"] * agent["idx"] / cfg["n"]
            time.sleep(max(0.0, at - time.time()))
            started = time.time()
            rec["ask_attempts"] += 1
            try:
                reply = client.request("POST", f"/tasks/{agent['target_task']}/ask",
                                       target=agent["target_name"], text=f"ping {round_no}")
                rec["asks"].append([reply["id"], agent["target_name"], started, time.time()])
            except BoardError as error:
                cause = error.__context__
                reason = getattr(cause, "reason", cause)
                rec["errors"].append("ask:" + error.code + (":" + type(reason).__name__ + str(getattr(reason, "errno", "")) if reason else ""))

    threads = []
    clients: dict[int, Counting] = {}
    for agent in agents:
        session = paths.read_session(agent["selector"])
        rec = state[agent["idx"]] = {"name": agent["name"], "recv": [], "asks": [], "answers": [], "errors": [], "ask_attempts": 0, "answer_attempts": 0}
        clients[agent["idx"]] = client = Counting(paths.socket, session)
        threads.append(threading.Thread(target=listen, args=(agent, client, rec), daemon=True))
        threads.append(threading.Thread(target=send, args=(agent, client, rec), daemon=True))
    for thread in threads:
        thread.start()
    time.sleep(max(0.0, cfg["t_end"] - time.time()))
    stop.set()
    out = {str(idx): {**rec, "first_refusal": clients[idx].first_refusal} for idx, rec in state.items()}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    os._exit(0)


# --------------------------------------------------------------------------- parent

class Sampler(threading.Thread):
    """Sample the server's memory, CPU seconds and open files once a second."""

    def __init__(self, pid: int) -> None:
        super().__init__(daemon=True)
        self.pid, self.rows, self.halt = pid, [], threading.Event()

    def _pids(self) -> list[int]:
        out = subprocess.run(["pgrep", "-P", str(self.pid)], capture_output=True, text=True).stdout.split()
        return [self.pid, *map(int, out)]

    def run(self) -> None:
        tick = 0
        while not self.halt.is_set():
            rss, cpu, files = 0, 0.0, None
            for pid in self._pids():
                ps = subprocess.run(["ps", "-o", "rss=,time=", "-p", str(pid)], capture_output=True, text=True).stdout.split()
                if len(ps) == 2:
                    rss += int(ps[0])
                    cpu += sum(float(part) * 60 ** k for k, part in enumerate(reversed(ps[1].split(":"))))
            if tick % 2 == 0:
                lsof = subprocess.run(["lsof", "-n", "-P", "-p", str(self.pid)], capture_output=True, text=True).stdout
                files = max(0, len(lsof.splitlines()) - 1)
            self.rows.append({"t": time.time(), "rss_kb": rss, "cpu_s": cpu, "files": files})
            tick += 1
            self.halt.wait(1.0)


class OwnerProbe:
    """Authenticated owner reads of one task, timed."""

    def __init__(self, paths: object) -> None:
        from agent_board.client import Client

        opened = Client(paths.socket, owner_token=paths.owner_token()).request("POST", "/owner/open")
        address = urlsplit(str(opened["origin"]))
        self.host, self.port = address.hostname, address.port
        conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
        conn.request("GET", "/login?code=" + str(opened["code"]))
        reply = conn.getresponse()
        reply.read()
        self.cookie = (reply.getheader("Set-Cookie") or "").split(";")[0]
        conn.close()
        self.samples: list[tuple[float, str, int, float]] = []

    def read(self, task: str) -> None:
        for path in (f"/api/v1/tasks/{task}", f"/api/v1/tasks/{task}/events"):
            started = time.time()
            status = 0
            try:
                conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
                conn.request("GET", path, headers={"Cookie": self.cookie})
                reply = conn.getresponse()
                reply.read()
                status = reply.status
                conn.close()
            except OSError:
                status = -1
            self.samples.append((started, path, status, (time.time() - started) * 1000))


def _scratch_paths(scratch: Path, env: dict[str, str]):  # type: ignore[no-untyped-def]
    """Build Paths for the disposable board only; never fall back to the real home."""
    from agent_board.paths import Paths

    saved = {k: os.environ.get(k) for k in ("BOARD_HOME", "BOARD_STATE")}
    os.environ.update(BOARD_HOME=env["BOARD_HOME"], BOARD_STATE=env["BOARD_STATE"])
    try:
        paths = Paths()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    if scratch not in paths.socket.parents:
        raise RuntimeError("refusing to use a board outside the scratch directory")
    return paths


def _cli(env: dict[str, str], cwd: Path, *args: str, selector: str | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-c", _MAIN, *(["--as", selector] if selector else []), *args]
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)


def _worker_argv() -> list[str]:
    return [sys.executable, str(Path(__file__).resolve()), "--worker"]


def _focus(i: int) -> str:
    return chr(97 + i // 26 % 26) + chr(97 + i % 26) + "x"


def run_level(agents: int, *, rounds: int = 3, gap: float = 8.0, drain: float = 8.0,
              max_waiters: int | None = None, workers: int = 10, scratch_dir: str | None = None,
              spread: float = 0.0, backlog: int | None = None, warm: float = _WARM) -> dict:
    """Run one level on a fresh disposable board and return its measurements."""
    scratch = Path(tempfile.mkdtemp(prefix="swb", dir=scratch_dir or "/tmp"))
    extra = {"BOARD_MAX_WAITERS": str(max_waiters)} if max_waiters else {}
    env = _clean_env(scratch, extra)
    (scratch / "tool-home").mkdir()
    repo = scratch / "proj"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "brief.md").write_text("bench\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=bench", "-c", "user.email=bench@localhost", "commit", "-qm", "x"], check=True)
    log = open(scratch / "serve.log", "w")
    boot = _MAIN
    if backlog:
        # Experiment only: lift the Unix listener's accept backlog without touching product code.
        boot = f"import socketserver;socketserver.UnixStreamServer.request_queue_size={int(backlog)};" + _MAIN
    server = subprocess.Popen([sys.executable, "-c", boot, "serve", "--port", "0"], cwd=repo, env=env,
                              stdout=log, stderr=log, stdin=subprocess.DEVNULL)
    sampler: Sampler | None = None
    result: dict = {"agents": agents, "max_waiters": max_waiters or "default", "spread_s": spread,
                    "backlog": backlog or "default(5)"}
    try:
        for _ in range(100):
            if (scratch / "st" / "board.sock").exists():
                break
            if server.poll() is not None:
                raise RuntimeError("board failed to start: " + (scratch / "serve.log").read_text()[-400:])
            time.sleep(0.1)
        from agent_board.client import Client

        paths = _scratch_paths(scratch, env)
        sampler = Sampler(server.pid)
        sampler.start()

        lead_line = _cli(env, repo, "join", "claude-lead", "--kind", "claude", "--channel", "bench").stdout.strip()
        lead = lead_line.split()[-1]
        _cli(env, repo, "lead", "take", "bench", selector=lead)
        _cli(env, repo, "team", "create", "bench", "words", selector=lead)

        def join(i: int) -> tuple[float, str, str]:
            name = f"codex-builder-{_focus(i)}"
            started = time.time()
            done = _cli(env, repo, "join", name, "--kind", "codex", "--channel", "bench", "--team", "words")
            return time.time() - started, name, done.stdout.strip().split()[-1] if done.returncode == 0 else ""

        wall = time.time()
        with ThreadPoolExecutor(8) as pool:
            joined = list(pool.map(join, range(agents)))
        result["join"] = {**_stats([j[0] * 1000 for j in joined]), "unit": "ms", "failed": sum(1 for j in joined if not j[2]),
                          "wall_s": round(time.time() - wall, 2)}
        if result["join"]["failed"]:
            raise RuntimeError("joins failed")

        lead_client = Client(paths.socket, paths.read_session(lead))
        tasks = []
        started = time.time()
        for i, (_, name, _) in enumerate(joined):
            event = lead_client.request("POST", "/tasks", channel="bench", brief=f"bench task {i}", builder=name,
                                        reviewer="claude-lead", owned_files=[f"f{i}.txt"], team="words")
            tasks.append(str(event["task_id"]))
        result["task_create"] = {"total_s": round(time.time() - started, 2), "per_task_ms": round((time.time() - started) / agents * 1000, 1)}

        probe = OwnerProbe(paths)
        for _ in range(10):
            probe.read(tasks[0])
        idle = [s[3] for s in probe.samples]
        probe.samples.clear()

        db = scratch / "home" / "board.db"
        size = lambda: _db_bytes(db)  # noqa: E731
        size_before = size()
        events_before = int(str(event["id"])[2:])

        t_start = time.time() + 3
        t_end = t_start + warm + (rounds - 1) * gap + gap + drain
        n_workers = max(1, min(workers, agents))
        procs = []
        for w in range(n_workers):
            part = [{"idx": i, "name": joined[i][1], "selector": joined[i][2],
                     "target_name": joined[(i + 1) % agents][1], "target_task": tasks[(i + 1) % agents]}
                    for i in range(w, agents, n_workers)]
            cfg = {"agents": part, "rounds": rounds, "warm": warm, "gap": gap, "spread": spread, "n": agents, "t_start": t_start, "t_end": t_end}
            cfg_file = scratch / f"worker{w}.json"
            cfg_file.write_text(json.dumps(cfg))
            proc = subprocess.Popen(_worker_argv(), env=env, text=True,
                                    stdin=cfg_file.open(), stdout=subprocess.PIPE, stderr=(scratch / f"worker{w}.err").open("w"))
            procs.append(proc)

        posts: list[tuple[int, str, float, float]] = []
        stop_probe = threading.Event()

        def probe_loop() -> None:
            time.sleep(max(0.0, t_start + warm - time.time()))
            while not stop_probe.is_set():
                probe.read(tasks[0])
                stop_probe.wait(0.5)

        probe_thread = threading.Thread(target=probe_loop, daemon=True)
        probe_thread.start()

        def post(i: int, round_no: int) -> None:
            started = time.time()
            try:
                reply = lead_client.request("POST", f"/tasks/{tasks[i]}/post", text=f"note {round_no}")
                posts.append((i, str(reply["id"]), started, time.time()))
            except Exception as error:  # count failures instead of aborting the run
                posts.append((i, "ERR:" + type(error).__name__, started, time.time()))

        load_start = t_start + warm
        for round_no in range(rounds):
            for i in range(agents):
                time.sleep(max(0.0, load_start + round_no * gap + spread * i / agents - time.time()))
                post(i, round_no)

        outputs: list[dict] = []
        exit_codes: list[int] = []
        for proc in procs:
            out, _ = proc.communicate(timeout=max(60, t_end - time.time() + 60))
            exit_codes.append(proc.returncode)
            try:
                outputs.append(json.loads(out) if out else {})
            except ValueError:
                outputs.append({})
        stop_probe.set()
        result["worker_stderr"] = "".join((scratch / f"worker{w}.err").read_text()[-300:] for w in range(n_workers)).strip()[-600:]
        probe_thread.join(5)
        sampler.halt.set()
        sampler.join(5)
        merged: dict[int, dict] = {int(k): v for out in outputs for k, v in out.items()}
        invalid = _invalid_reason(agents, exit_codes, merged)
        if invalid is None:
            result.update(_analyse(agents, rounds, merged, posts, tasks, t_start + warm))
            invalid = _short_attempts(result["operations"])
        if invalid is not None:
            result["invalid_run"] = invalid
        under = [s[3] for s in probe.samples]
        result["owner_page_ms"] = {"idle": _stats(idle), "under_load": _stats(under),
                                   "errors": sum(1 for s in probe.samples if s[2] != 200)}
        result["resources"] = _resources(sampler.rows, load_start, t_end)
        seen_ids = [int(p[1][2:]) for p in posts if p[1].startswith("e-")]
        for rec in merged.values():
            seen_ids += [int(a[0][2:]) for a in rec["asks"]] + [int(a[1][2:]) for a in rec["answers"] if a[1]]
        last_event = max([*seen_ids, events_before])
        size_after = size()
        events_added = max(1, last_event - events_before)
        result["db"] = {"bytes_before_load": size_before, "bytes_after": size_after, "events_total": last_event,
                        "bytes_per_1000_events_load": round((size_after - size_before) / events_added * 1000),
                        "bytes_per_1000_events_all": round(size_after / max(1, last_event) * 1000)}
        log_tail = (scratch / "serve.log").read_text()
        result["server_log_errors"] = sum(1 for line in log_tail.splitlines() if "error" in line.lower() or "failed" in line.lower())
        return result
    finally:
        if sampler is not None:
            sampler.halt.set()
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
        shutil.rmtree(scratch, ignore_errors=True)


def _invalid_reason(agents: int, exit_codes: list[int], merged: dict[int, dict]) -> str | None:
    """Return why the run cannot be analysed (a worker died or the roster is wrong), else None."""
    bad = [i for i, code in enumerate(exit_codes) if code != 0]
    if bad:
        return f"worker_failed: {len(bad)} of {len(exit_codes)} workers exited non-zero"
    if set(merged) != set(range(agents)):
        missing = sorted(set(range(agents)) - set(merged))
        return f"roster_mismatch: {len(missing)} of {agents} agents missing from worker results"
    return None


def _short_attempts(operations: dict[str, dict[str, int]]) -> str | None:
    """Flag a run where agents attempted fewer sends than planned (a sender thread died)."""
    for name in ("ask", "post"):
        if operations[name]["attempted"] != operations[name]["planned"]:
            return f"attempts_short: {name} attempted {operations[name]['attempted']} of {operations[name]['planned']}"
    return None


def _db_bytes(db: Path) -> int:
    """Logical database size (pages in use, WAL included), read-only."""
    import sqlite3

    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10) as conn:
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        size = conn.execute("PRAGMA page_size").fetchone()[0]
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    return (pages - free) * size


def _analyse(agents: int, rounds: int, merged: dict[int, dict], posts: list, tasks: list[str], load_start: float) -> dict:
    recv: dict[int, dict[str, list[float]]] = {i: {} for i in range(agents)}
    for idx, rec in merged.items():
        for event_id, _, at in rec["recv"]:
            recv[idx].setdefault(event_id, []).append(at)
    expected: dict[int, dict[str, tuple[str, float]]] = {i: {} for i in range(agents)}
    ask_start: dict[str, float] = {}
    for rec in merged.values():
        for event_id, target, started, _ in rec["asks"]:
            tidx = next((i for i, r in merged.items() if r["name"] == target), -1)
            expected[tidx][event_id] = ("ask", started)
            ask_start[event_id] = started
    answer_of: dict[str, str] = {}
    for rec in merged.values():
        for ask_id, answer_id, author, _ in rec["answers"]:
            if answer_id:
                answer_of[ask_id] = answer_id
                asker = next((i for i, r in merged.items() if r["name"] == author), -1)
                expected[asker][answer_id] = ("answer", ask_start.get(ask_id, 0.0))
    post_start: dict[str, float] = {}
    for i, event_id, started, _ in posts:
        if event_id.startswith("e-"):
            expected[i][event_id] = ("post", started)
            post_start[event_id] = started
    lost = dup = 0
    received_by_kind = {"ask": 0, "answer": 0, "post": 0}
    dups: list[str] = []
    post_lat, ask_lat, rtt = [], [], []
    for i in range(agents):
        for event_id, (kind, started) in expected[i].items():
            seen = recv[i].get(event_id, [])
            if not seen:
                lost += 1
                continue
            if len(seen) > 1:
                dups.append(f"{kind}:{event_id}x{len(seen)} gap={seen[-1] - seen[0]:.1f}s")
            dup += len(seen) - 1
            received_by_kind[kind] += 1
            latency = (seen[0] - started) * 1000
            {"post": post_lat, "ask": ask_lat, "answer": rtt}[kind].append(latency)
    sent = sum(len(e) for e in expected.values())
    errors: dict[str, int] = {}
    for rec in merged.values():
        for code in rec["errors"]:
            errors[code] = errors.get(code, 0) + 1
    for _, event_id, _, _ in posts:
        if not event_id.startswith("e-"):
            errors["post:" + event_id[4:]] = errors.get("post:" + event_id[4:], 0) + 1
    accepted_posts = sum(1 for p in posts if p[1].startswith("e-"))
    asks_accepted = sum(len(r["asks"]) for r in merged.values())
    answers_accepted = sum(1 for r in merged.values() for a in r["answers"] if a[1])
    operations = {
        "ask": {"planned": agents * rounds, "attempted": sum(r["ask_attempts"] for r in merged.values()),
                "accepted": asks_accepted, "received": received_by_kind["ask"]},
        "answer": {"planned": received_by_kind["ask"], "attempted": sum(r["answer_attempts"] for r in merged.values()),
                   "accepted": answers_accepted, "received": received_by_kind["answer"]},
        "post": {"planned": agents * rounds, "attempted": len(posts), "accepted": accepted_posts,
                 "received": received_by_kind["post"]},
    }
    for op in operations.values():
        op["failed"] = op["attempted"] - op["accepted"]
    refused = sum(1 for rec in merged.values() if rec["first_refusal"] is not None)
    refused_in_warmup = sum(1 for rec in merged.values() if rec["first_refusal"] is not None and rec["first_refusal"] < load_start)
    return {
        "listeners": {"agents": agents, "refused_during_warmup": refused_in_warmup, "refused_any": refused,
                      "no_refusal_seen_before_load": agents - refused_in_warmup},
        "operations": operations,
        "messages": {"expected_deliveries": sent, "lost": lost, "duplicates": dup, "duplicate_sample": dups[:5]},
        "latency_ms": {"post_delivery": _stats(post_lat), "ask_delivery": _stats(ask_lat), "ask_answer_roundtrip": _stats(rtt)},
        "worker_errors": errors,
    }


def _resources(rows: list[dict], start: float, end: float) -> dict:
    window = [r for r in rows if start - 1 <= r["t"] <= end]
    if len(window) < 2:
        return {}
    cpu = [(b["cpu_s"] - a["cpu_s"]) / max(1e-6, b["t"] - a["t"]) * 100 for a, b in itertools.pairwise(window)]
    files = [r["files"] for r in rows if r["files"] is not None]
    return {"rss_mb_max": round(max(r["rss_kb"] for r in rows) / 1024, 1), "rss_mb_idle_start": round(rows[0]["rss_kb"] / 1024, 1),
            "cpu_pct_avg_load": round(sum(cpu) / len(cpu), 1), "cpu_pct_peak_1s": round(max(cpu), 1),
            "open_files_max": max(files, default=None), "open_files_start": files[0] if files else None}


def main() -> int:
    if "--worker" in sys.argv:
        _worker()
        return 0
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agents", default="10,30,60,100", help="comma-separated agent counts")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--drain", type=float, default=8.0, help="seconds to keep listening after the last round")
    parser.add_argument("--gap", type=float, default=8.0, help="seconds between burst rounds")
    parser.add_argument("--max-waiters", type=int, default=None, help="set BOARD_MAX_WAITERS (server default 32, hard max 63)")
    parser.add_argument("--spread", type=float, default=0.0, help="spread each round's sends over this many seconds (0 = one burst)")
    parser.add_argument("--backlog", type=int, default=None, help="experiment: raise the Unix listener backlog (shipped value is 5)")
    parser.add_argument("--workers", type=int, default=10, help="listener processes")
    parser.add_argument("--out", help="write JSON results here")
    args = parser.parse_args()
    results = []
    for count in (int(v) for v in args.agents.split(",")):
        outcome = run_level(count, rounds=args.rounds, gap=args.gap, drain=args.drain, max_waiters=args.max_waiters, workers=args.workers,
                            spread=args.spread, backlog=args.backlog)
        results.append(outcome)
        print(json.dumps(outcome), flush=True)
        if "invalid_run" in outcome:
            break
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2))
    return 1 if any("invalid_run" in r for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
