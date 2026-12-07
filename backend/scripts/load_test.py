"""Load test: a realistic question mix at rising concurrency; reports capacity.

    python -m scripts.load_test --url http://127.0.0.1:8001 --levels 1,2,4,8 --duration 60
    python -m scripts.load_test --api-key "$KEY" --output load_report.json

Each level runs N concurrent users for --duration seconds. Every user sends a
question, waits for the answer, then sends the next (closed loop). The mix:
repeated popular questions (cache hits), fresh analytical questions (model +
database), help/small talk, and out-of-scope requests, so the numbers reflect
real traffic rather than a single best or worst case.

Reports per level: throughput, p50/p95/p99 latency, and status counts. 429/503
are counted separately: they are deliberate load shedding, not failures. The
"capacity" line is the highest level that met --p95-target with no 5xx other
than 503 and at most 5% of requests shed.

All simulated users share one identity unless --api-key/--bearer differ, so run
the API with RATE_LIMIT_PER_MINUTE=0 when measuring capacity: the per-user rate
limit is a fairness policy, not a capacity limit.
"""
import argparse
import asyncio
import json
import random
import statistics
import time
from typing import Dict, List

import httpx

POPULAR = [  # asked again and again: should be served from cache after the first time
    "How many orders were placed in 2024?",
    "Total revenue by product category",
    "Top 5 customers by lifetime spend",
]
FRESH = [  # need the model and the database
    "Average order value by country in 2025",
    "Which warehouse has the most inventory units?",
    "Monthly revenue trend for 2025",
    "Return rate by product category",
    "How many customers signed up in 2025?",
    "Top 3 products by number of reviews",
    "Revenue by payment method in 2024",
    "Number of open support tickets by country",
]
LIGHT = ["hi", "what can you do?", "show me the tables", "tell me a joke", "what's the weather in Paris?"]


def pick(rng: random.Random) -> str:
    r = rng.random()
    if r < 0.40:
        return rng.choice(POPULAR)
    if r < 0.80:
        return rng.choice(FRESH)
    return rng.choice(LIGHT)


def pct(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))]


async def user(client: httpx.AsyncClient, url: str, stop_at: float, rng: random.Random, out: List[Dict]) -> None:
    while time.monotonic() < stop_at:
        question = pick(rng)
        started = time.perf_counter()
        try:
            r = await client.post(url + "/api/chat", json={"message": question})
            status = r.status_code
            code = r.json().get("error_code") if status == 200 else None
        except httpx.HTTPError as exc:
            status, code = 0, type(exc).__name__
        out.append({"q": question, "status": status, "code": code, "s": time.perf_counter() - started})
        if status in (429, 503):
            await asyncio.sleep(1.0)  # honour back-pressure like a real client


async def run_level(url: str, users: int, duration: float, headers: Dict[str, str], seed: int) -> Dict:
    out: List[Dict] = []
    stop_at = time.monotonic() + duration
    timeout = httpx.Timeout(180.0, connect=5.0)
    limits = httpx.Limits(max_connections=users + 4)
    async with httpx.AsyncClient(headers=headers, timeout=timeout, limits=limits) as client:
        started = time.monotonic()
        await asyncio.gather(*(user(client, url, stop_at, random.Random(seed + i), out) for i in range(users)))
        elapsed = time.monotonic() - started
    ok = [r["s"] for r in out if r["status"] == 200]
    statuses: Dict[str, int] = {}
    for r in out:
        statuses[str(r["status"])] = statuses.get(str(r["status"]), 0) + 1
    errors_5xx = sum(n for s, n in statuses.items() if s.startswith("5") and s != "503") + statuses.get("0", 0)
    return {
        "users": users, "requests": len(out), "seconds": round(elapsed, 1),
        "throughput_rps": round(len(ok) / elapsed, 3) if elapsed else 0.0,
        "p50_s": round(pct(ok, 50), 2), "p95_s": round(pct(ok, 95), 2), "p99_s": round(pct(ok, 99), 2),
        "mean_s": round(statistics.mean(ok), 2) if ok else 0.0,
        "statuses": statuses, "errors_5xx": errors_5xx,
        "shed": statuses.get("429", 0) + statuses.get("503", 0),
        "timeouts": sum(1 for r in out if r["code"] in ("llm_timeout", "deadline_exceeded")),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:8001")
    ap.add_argument("--levels", default="1,2,4,8")
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--p95-target", type=float, default=15.0)
    ap.add_argument("--api-key", default="")
    ap.add_argument("--bearer", default="")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--output", default="")
    args = ap.parse_args()
    headers = {}
    if args.api_key:
        headers["X-API-Key"] = args.api_key
    if args.bearer:
        headers["Authorization"] = f"Bearer {args.bearer}"
    report = {"url": args.url, "p95_target_s": args.p95_target, "levels": []}
    capacity = 0
    for users in [int(x) for x in args.levels.split(",") if x.strip()]:
        level = asyncio.run(run_level(args.url, users, args.duration, headers, args.seed))
        report["levels"].append(level)
        # Shedding is deliberate, but a level where many requests are refused is not "within capacity".
        shed_ratio = level["shed"] / max(level["requests"], 1)
        meets = (level["errors_5xx"] == 0 and level["p95_s"] <= args.p95_target and level["throughput_rps"] > 0
                 and shed_ratio <= 0.05)
        if meets:
            capacity = users
        print(f"users={users:<3} req={level['requests']:<4} rps={level['throughput_rps']:<6} "
              f"p50={level['p50_s']:<6} p95={level['p95_s']:<6} p99={level['p99_s']:<6} "
              f"shed={level['shed']:<3} 5xx={level['errors_5xx']:<3} timeouts={level['timeouts']:<3} "
              f"{'OK' if meets else 'over target'}", flush=True)
    report["capacity_users"] = capacity
    print(f"capacity: {capacity} concurrent users within p95 <= {args.p95_target}s and no unplanned 5xx")
    if args.output:
        with open(args.output, "w") as f:
            json.dump(report, f, indent=2)


if __name__ == "__main__":
    main()
