import asyncio
import csv
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from math import ceil
from pathlib import Path
from time import perf_counter

import httpx
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from app import SEARCH_SQL, connection, password_hash, prefix
from data import CASES, TOTAL, rows

URL = "http://api:8000"
LEVELS = (1, 10, 100, 1000)
DURATION = 60
INDEX = Path("index.sql").read_text()


def prepare(db):
    if db.info.dbname != "indexes":
        raise RuntimeError("Expected isolated indexes database")
    count = db.execute("SELECT count(*) FROM users").fetchone()[0]
    if count == 0:
        hashed = password_hash.hash("benchmark-only")
        with db.transaction(), db.cursor() as cur:
            with cur.copy("""COPY users (first_name,last_name,birth_date,gender,city,password_hash)
                             FROM STDIN""") as copy:
                for row in rows():
                    copy.write_row((*row, hashed))
    if db.execute("SELECT count(*) FROM users").fetchone()[0] != TOTAL:
        raise RuntimeError("Expected exactly one million profiles")
    db.execute("ANALYZE users")
    return db.execute("SELECT min(id) FROM users").fetchone()[0]


def params(pair):
    return dict(zip(("first_name", "last_name"), pair))


def verify(db, client):
    expected = {}
    for pair in CASES + [("%", "_"), ("Гле", "Шар"), ("гле", "Фом")]:
        ids = [r[0] for r in db.execute("""
            SELECT id FROM users WHERE starts_with(first_name, %s)
            AND starts_with(last_name, %s) ORDER BY id""", pair)]
        response = client.get("/user/search", params=params(pair)).raise_for_status()
        users = response.json()
        if [u["id"] for u in users] != ids or any("password_hash" in u for u in users):
            raise ValueError(pair)
        if pair in CASES:
            if not ids:
                raise ValueError("Empty benchmark case")
            expected[pair] = response.content
    for query in ({"first_name": "А"}, params(("", "И"))):
        if client.get("/user/search", params=query).status_code != 422:
            raise ValueError(query)
    return expected


async def measure(headers, expected, level, seconds):
    limits = httpx.Limits(max_connections=level, max_keepalive_connections=level)
    timings, errors = [], Counter()
    async with httpx.AsyncClient(base_url=URL, headers=headers, limits=limits,
                                 timeout=120, trust_env=False) as client:
        async def worker(i):
            while perf_counter() < deadline:
                pair = CASES[i % len(CASES)]
                i += 1
                start = perf_counter()
                try:
                    r = await client.get("/user/search", params=params(pair))
                    if r.status_code != 200:
                        errors[str(r.status_code)] += 1
                    elif r.content != expected[pair]:
                        errors["invalid"] += 1
                    else:
                        timings.append((perf_counter() - start) * 1000)
                except httpx.HTTPError as exc:
                    errors[type(exc).__name__] += 1

        begin = perf_counter()
        deadline = begin + seconds
        await asyncio.gather(*(worker(i) for i in range(level)))
        elapsed = perf_counter() - begin
    timings.sort()

    def percentile(p):
        return round(timings[ceil(len(timings) * p) - 1], 2) if timings else None

    return dict(seconds=round(elapsed, 3), ok=len(timings), failures=errors.total(),
                errors=dict(errors), rps=round(len(timings) / elapsed, 3),
                p50=percentile(.5), p95=percentile(.95), p99=percentile(.99))


def report(out, results, counts):
    lines = ["# ДЗ №2. Производительность индексов", "",
             "PostgreSQL 16, FastAPI, один процесс Uvicorn, httpx. Миллион анкет.",
             "Число совпадений по парам префиксов — " + str(counts), "",
             "Для каждого уровня после 15 с прогрева клиенты 60 с отправляли запросы "
             "по кругу. Время включает завершение начатых запросов. "
             "RPS и перцентили учитывают только корректные ответы.", "",
             "Сначала использовалась схема ДЗ №1. Затем добавлен B-tree по фамилии "
             "и имени. Фамилия стоит первой из-за большего разнообразия фамилий. "
             "Обычный B-tree по полям TEXT при LC_COLLATE=C позволяет "
             "планировщику использовать индекс для префиксного LIKE. "
             "Индекс на lower() не соответствует регистрозависимому условию. "
             "Сортировка по id может потребовать отдельного шага.", "",
             "~~~sql", INDEX, "~~~", "",
             "| Серия | Клиенты | RPS | p50 мс | p95 мс | p99 мс | Ошибки |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for r in results:
        lines.append("| " + " | ".join(str(r[k]) for k in
                     ("phase", "level", "rps", "p50", "p95", "p99", "failures")) + " |")
    for metric, label in [("p95", "Latency p95 (ms)"), ("rps", "Throughput (req/s)")]:
        fig, ax = plt.subplots()
        for phase in ("before", "after"):
            ax.plot(LEVELS, [r[metric] for r in results if r["phase"] == phase],
                    marker="o", label=phase)
        ax.set(xscale="log", xlabel="Concurrent clients", ylabel=label)
        ax.legend()
        fig.savefig(out / f"{metric}.png", bbox_inches="tight")
        plt.close(fig)
        lines.extend(["", f"![{label}]({metric}.png)"])
    lines.extend(["", "## Изменение производительности"])
    for a, b in zip(results[:4], results[4:]):
        if a["failures"] or b["failures"] or not a["rps"] or not a["p95"] or not b["p95"]:
            lines.append(f"- {a['level']} клиентов — проверить ошибки и объём выборки.")
        else:
            lines.append(f"- {a['level']} клиентов — изменение RPS "
                         f"{b['rps']/a['rps']-1:+.1%}, изменение p95 "
                         f"{b['p95']/a['p95']-1:+.1%}.")
    for phase in ("before", "after"):
        lines.extend(["", f"## EXPLAIN {phase}", "~~~",
                      (out / f"{phase}.txt").read_text(), "~~~"])
    (out / "report.md").write_text("\n".join(lines), encoding="utf8")


async def run(db, client, out):
    user_id = prepare(db)
    token = client.post("/login", json={"user_id": user_id, "password": "benchmark-only"}
                        ).raise_for_status().json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    client.headers.update(headers)
    if sys.argv[1:] == ["--check"]:
        verified = verify(db, client)
        print({k: len(json.loads(v)) for k, v in verified.items()})
        return
    if sys.argv[1:] != ["--load"]:
        raise SystemExit("Specify --check or --load")
    results = []
    for phase in ("before", "after"):
        if phase == "before":
            db.execute("DROP INDEX IF EXISTS users_search_prefix_idx")
        else:
            db.execute(INDEX)
        checked = verify(db, client)
        if phase == "before":
            expected = checked
        elif checked != expected:
            raise ValueError("Search results changed")
        with (out / f"{phase}.txt").open("w", encoding="utf8") as f:
            for row in db.execute("SELECT indexdef FROM pg_indexes WHERE tablename='users'"):
                print(row[0], file=f)
            for pair in CASES:
                print(pair, file=f)
                for row in db.execute("EXPLAIN (ANALYZE, BUFFERS) " + SEARCH_SQL,
                                      tuple(map(prefix, pair))):
                    print(row[0], file=f)
        for level in LEVELS:
            print(phase, level)
            await measure(headers, expected, level, 15)
            stats = await measure(headers, expected, level, DURATION)
            result = dict(phase=phase, level=level, **stats)
            print(result)
            with (out / "summary.csv").open("a", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=result)
                if not results:
                    writer.writeheader()
                writer.writerow(result)
            results.append(result)
    report(out, results, {k: len(json.loads(v)) for k, v in expected.items()})


if __name__ == "__main__":
    folder = Path("/results") / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    folder.mkdir()
    with connection() as db, httpx.Client(base_url=URL, timeout=60, trust_env=False) as client:
        db.autocommit = True
        asyncio.run(run(db, client, folder))
