"""Fixed-concurrency HTTP load generator for the local backend.

No third-party load runner is needed on Windows:

    python scripts/loadtest.py --base-url http://127.0.0.1:8010 \
        --concurrency 50 --duration 20

It reports client-side throughput and latency percentiles, then prints the
server-side view from /api/metrics so the two can be compared.
"""

import argparse
import asyncio
import statistics
import sys
import time

import httpx

PROFILES = {
    "read": [
        ("GET", "/api/health"),
        ("GET", "/api/scripts"),
        ("GET", "/api/rooms"),
    ],
    "health": [("GET", "/api/health")],
    "scripts": [("GET", "/api/scripts")],
    "lobby": [("GET", "/api/rooms")],
}


def percentile(samples, fraction):
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


async def worker(client, endpoints, deadline, results, semaphore):
    index = 0
    while asyncio.get_running_loop().time() < deadline:
        method, path = endpoints[index % len(endpoints)]
        index += 1
        async with semaphore:
            # perf_counter, not loop.time(): the event loop clock has a 15 ms
            # granularity on Windows, which would quantize every latency here.
            started = time.perf_counter()
            try:
                response = await client.request(method, path)
                status = response.status_code
            except httpx.HTTPError:
                status = 0
            elapsed_ms = (time.perf_counter() - started) * 1000
        results.append((status, elapsed_ms))


async def run(base_url, endpoints, concurrency, duration, limits):
    timeout = httpx.Timeout(10.0, connect=5.0)
    results = []
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout, limits=limits) as client:
        # Warm the connection pool and any cold caches outside the measurement.
        for method, path in endpoints:
            await client.request(method, path)

        semaphore = asyncio.Semaphore(concurrency)
        deadline = asyncio.get_running_loop().time() + duration
        started = time.perf_counter()
        tasks = [
            asyncio.create_task(worker(client, endpoints, deadline, results, semaphore))
            for _ in range(concurrency)
        ]
        while any(not task.done() for task in tasks):
            await asyncio.sleep(0.5)
        wall = (time.perf_counter() - started)
        for task in tasks:
            task.cancel()

        metrics = {}
        try:
            metrics = (await client.get("/api/metrics")).json()
        except httpx.HTTPError:
            pass

    return results, wall, metrics


def report(results, wall, endpoints, concurrency, duration, metrics):
    latencies = [elapsed for _, elapsed in results]
    statuses = {}
    for status, _ in results:
        statuses[status] = statuses.get(status, 0) + 1

    ok = sum(count for status, count in statuses.items() if 200 <= status < 300)
    print(f"targets: {', '.join(path for _, path in endpoints)}")
    print(f"concurrency={concurrency} duration={duration}s wall={wall:.1f}s")
    print(f"requests={len(results)} ok={ok} ok_rate={ok / max(1, len(results)):.3f}")
    print(f"throughput={len(results) / wall:.1f} req/s")
    print(
        "latency_ms p50={:.1f} p90={:.1f} p95={:.1f} p99={:.1f} max={:.1f} avg={:.1f}".format(
            percentile(latencies, 0.50),
            percentile(latencies, 0.90),
            percentile(latencies, 0.95),
            percentile(latencies, 0.99),
            max(latencies) if latencies else 0.0,
            statistics.fmean(latencies) if latencies else 0.0,
        )
    )
    print("status: " + " ".join(f"{code}x{count}" for code, count in sorted(statuses.items())))

    families = metrics.get("families", {})
    http = families.get("http", {})
    if http:
        print("\nserver-side (per route, whole process lifetime):")
        for label, entry in sorted(http.items(), key=lambda item: -item[1]["count"]):
            print(
                f"  {label:<44} n={entry['count']:<6} p50={entry['p50_ms']:<7} "
                f"p95={entry['p95_ms']:<7} p99={entry['p99_ms']:<7} err={entry['error_rate']}"
            )
    storage = families.get("storage", {})
    if storage:
        print("\nstorage:")
        for label, entry in sorted(storage.items(), key=lambda item: -item[1]["count"]):
            print(
                f"  {label:<24} n={entry['count']:<6} p50={entry['p50_ms']:<7} "
                f"p99={entry['p99_ms']:<7} max={entry['max_ms']}"
            )
    limiter = families.get("ratelimit", {})
    if limiter:
        print("rate limit: " + " ".join(f"{label}={entry['errors']}" for label, entry in limiter.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--profile", default="read", choices=sorted(PROFILES))
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--duration", type=float, default=20)
    parser.add_argument("--max-connections", type=int, default=0)
    args = parser.parse_args()

    endpoints = PROFILES[args.profile]
    limits = httpx.Limits(
        max_connections=args.max_connections or args.concurrency,
        max_keepalive_connections=args.max_connections or args.concurrency,
    )
    results, wall, metrics = asyncio.run(
        run(args.base_url, endpoints, args.concurrency, args.duration, limits)
    )
    if not results:
        print("no requests completed; is the backend running?", file=sys.stderr)
        return 1

    report(results, wall, endpoints, args.concurrency, args.duration, metrics)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
