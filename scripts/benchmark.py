"""Closed-loop HTTP benchmark against the default synthetic seed."""

import argparse
import asyncio
import math
from time import perf_counter
from uuid import UUID

import httpx

from scripts.token import issue


async def run(base_url: str, clients: int, requests: int, warmup: int) -> None:
    identities = [
        {"Authorization": "Bearer " + issue(UUID(int=i), "physician", UUID(int=100))}
        for i in range(1, 51)
    ]
    async with httpx.AsyncClient(base_url=base_url, timeout=15, trust_env=False) as http:

        async def worker(offset: int, count: int) -> list[float]:
            times = []
            for n in range(offset, count, clients):
                path = "/patients" if (n // 50) % 2 == 0 else "/observations"
                start = perf_counter()
                response = await http.get(path + "?limit=25", headers=identities[n % 50])
                elapsed = (perf_counter() - start) * 1000
                response.raise_for_status()
                if len(response.json()["items"]) != 25:
                    raise RuntimeError("Expected the default seeded data")
                times.append(elapsed)
            return times

        async def phase(count: int) -> list[list[float]]:
            return await asyncio.gather(*(worker(i, count) for i in range(clients)))

        await phase(warmup)
        start = perf_counter()
        samples = await phase(requests)
        duration = perf_counter() - start
        times = sorted(value for batch in samples for value in batch)
        print(
            f"{len(times)} successful requests in {duration:.3f}s | {len(times) / duration:.2f} req/s"
        )
        print(
            " | ".join(
                f"p{p} {times[math.ceil(p * len(times) / 100) - 1]:.2f} ms" for p in (50, 95, 99)
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--clients", default=12, type=int)
    parser.add_argument("--requests", default=3000, type=int)
    parser.add_argument("--warmup", default=300, type=int)
    args = parser.parse_args()
    if min(args.clients, args.requests) < 1 or args.warmup < 0:
        parser.error("Use positive counts or zero warmup")
    asyncio.run(run(**vars(args)))
