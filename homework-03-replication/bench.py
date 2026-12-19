import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from math import ceil
from pathlib import Path
from statistics import median

import httpx
import psycopg

from app import password_hash
from data import rows

OUT = Path("/results")
N = 100_000
NODES = ["primary", "r1", "r2"]
PATHS = ["/user/get/1", "/user/search?first_name=Гле&last_name=Фом"]


def save(name, value):
    print(value)
    (OUT / name).write_text(json.dumps(value, indent=2, default=str))


def connect(host):
    return psycopg.connect(host=host, user="postgres", password="localbench",
                           dbname="social", connect_timeout=4, autocommit=True)


def query(host, sql, args=None):
    with connect(host) as db:
        return db.execute(sql, args).fetchall()


def wait_for(check):
    for _ in range(120):
        if check():
            return
        time.sleep(.5)
    raise TimeoutError("Replication condition not met")


def seed():
    with connect("primary") as db:
        if not db.execute("SELECT count(*) FROM users").fetchone()[0]:
            hashed = password_hash.hash("benchmark-only")
            with db.cursor() as cur:
                with cur.copy("""COPY users (first_name,last_name,birth_date,gender,city,password_hash)
                                 FROM STDIN""") as copy:
                    for row in islice(rows(), N):
                        copy.write_row((*row, hashed))
        db.execute("ANALYZE users")
        if db.execute("SELECT count(*) FROM users").fetchone()[0] != N:
            raise ValueError("Unexpected dataset")


def headers(service):
    response = httpx.post(f"http://{service}:8000/login",
                          json={"user_id": 1, "password": "benchmark-only"})
    return {"Authorization": "Bearer " + response.raise_for_status().json()["access_token"]}


def calls(host):
    return dict(query(host, """
        SELECT CASE WHEN query LIKE '%%WHERE first_name LIKE%%' THEN 'search' ELSE 'get' END,
               sum(calls)::bigint FROM pg_stat_statements
        WHERE query LIKE 'SELECT id, first_name, last_name, birth_date, gender, interests, city%%'
        GROUP BY 1
    """))


def measure(client, path, expected, workers, duration):
    def worker(_):
        samples = []
        errors = 0
        while time.monotonic() < deadline:
            start = time.monotonic()
            try:
                r = client.get(path)
                if r.status_code == 200 and r.content == expected:
                    samples.append((time.monotonic() - start) * 1000)
                else:
                    errors += 1
            except httpx.HTTPError:
                errors += 1
        return samples, errors

    start = time.monotonic()
    deadline = start + duration
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(worker, range(workers)))
    elapsed = time.monotonic() - start
    times = sorted(t for samples, _ in results for t in samples)
    if not times:
        raise RuntimeError("No valid responses")
    return dict(ok=len(times), errors=sum(e for _, e in results), seconds=elapsed,
                rps=len(times)/elapsed, p50=median(times), p95=times[ceil(.95*len(times))-1])


def reads(service):
    nodes = NODES if service == "api" else ["primary"]
    results = []
    with httpx.Client(base_url=f"http://{service}:8000", headers=headers(service)) as client:
        for method, path in zip(["get", "search"], PATHS):
            expected = httpx.get("http://baseline:8000" + path,
                                 headers=headers("baseline")).raise_for_status()
            if not expected.json():
                raise ValueError("Empty profile or search")
            for workers in (1, 10):
                measure(client, path, expected.content, workers, 3)
                before = {h: calls(h).get(method, 0) for h in nodes}
                stats = measure(client, path, expected.content, workers, 15)
                counts = {h: calls(h).get(method, 0) - before[h] for h in nodes}
                row = dict(method=method, clients=workers, calls=counts, **stats)
                print(row)
                results.append(row)
                if sum(counts.values()) != stats["ok"] or stats["errors"]:
                    raise ValueError("Check HTTP responses and SQL counters")
                if service == "api" and (counts["primary"] or min(counts["r1"], counts["r2"]) == 0):
                    raise ValueError("Unexpected routing")
    save(service + ".json", results)


def streams(host):
    return query(host, """SELECT application_name,state,sync_state,flush_lsn,replay_lsn
                          FROM pg_stat_replication ORDER BY 1""")


def check():
    for host in NODES:
        if query(host, "SELECT pg_is_in_recovery()")[0][0] != (host != "primary"):
            raise ValueError(host)
    query("primary", "INSERT INTO write_probe VALUES ('check',0) ON CONFLICT DO NOTHING RETURNING id")
    for host in NODES[1:]:
        wait_for(lambda: query(host, "SELECT id FROM write_probe WHERE run='check'"))
    save("async.json", streams("primary"))


def quorum(host, names):
    if names not in (["r1", "r2"], ["r1"], ["r2"]):
        raise ValueError(names)
    with connect(host) as db:
        db.execute("ALTER SYSTEM SET synchronous_standby_names = 'ANY 1 (" + ",".join(names) + ")'")
        db.execute("SELECT pg_reload_conf()")
    wait_for(lambda: [r[0] for r in streams(host) if r[1:3] == ("streaming", "quorum")] == names)
    save("quorum-" + host + ".json", streams(host))


def write():
    quorum("primary", NODES[1:])
    with connect("primary") as db, (OUT / "ack.txt").open("x") as log:
        db.execute("SET synchronous_commit=on")
        for i in range(1, 10001):
            try:
                db.execute("INSERT INTO write_probe VALUES ('failover', %s)", (i,))
            except psycopg.OperationalError as error:
                save("disconnect.json", dict(attempt=i, error=str(error), time=time.time()))
                return
            print(i, file=log, flush=True)
            time.sleep(.005)
    raise RuntimeError("Primary was not stopped during the test")


def recover():
    positions = {}
    for host in NODES[1:]:
        wait_for(lambda: query(host, """SELECT pg_is_in_recovery()
            AND pg_last_wal_replay_lsn() >= pg_last_wal_receive_lsn()
            AND NOT EXISTS (SELECT FROM pg_stat_wal_receiver WHERE status='streaming')""")[0][0])
        positions[host] = query(host, """SELECT pg_last_wal_receive_lsn(),pg_last_wal_replay_lsn(),
            pg_wal_lsn_diff(pg_last_wal_replay_lsn(),'0/0')::bigint""")[0]
    leader, follower = sorted(positions, key=lambda h: positions[h][2], reverse=True)
    save("positions.json", positions)
    if not query(leader, "SELECT pg_promote(true,30)")[0][0]:
        raise RuntimeError("Promotion failed")
    with connect(follower) as db:
        db.execute("ALTER SYSTEM SET primary_conninfo = 'host=" + leader +
                   " user=postgres password=localbench application_name=" + follower + "'")
        db.execute("SELECT pg_reload_conf()")
    quorum(leader, [follower])
    ack = set(map(int, (OUT / "ack.txt").read_text().splitlines()))
    actual = {r[0] for r in query(leader, "SELECT id FROM write_probe WHERE run='failover'")}
    query(leader, "INSERT INTO write_probe VALUES ('after',1) RETURNING id")
    wait_for(lambda: query(follower, "SELECT id FROM write_probe WHERE run='after'"))
    save("recovery.json", dict(writer=leader, reader=follower, acknowledged=len(ack),
                               stored=len(actual), missing=sorted(ack-actual),
                               unconfirmed=sorted(actual-ack), time=time.time()))


def smoke():
    with httpx.Client(base_url="http://api:8000", headers=headers("api")) as client:
        for path in PATHS:
            if not client.get(path).raise_for_status().json():
                raise ValueError(path)
    save("restored.json", dict(time=time.time(), paths=PATHS))


if __name__ == "__main__":
    {"seed": seed, "baseline": lambda: reads("baseline"), "check": check,
     "replicas": lambda: reads("api"), "write": write, "recover": recover,
     "smoke": smoke}[sys.argv[1]]()
