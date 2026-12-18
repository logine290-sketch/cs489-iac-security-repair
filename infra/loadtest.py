"""Load test for the Auto Scaling group: many visitors scan a Terraform file at once.

    ACCESS_CODE=... python3 infra/loadtest.py http://<load balancer> --users 16 --minutes 12
Prints one line every 30 seconds: requests per second, response times, refusals and servers seen.
"""
import argparse
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

CODE = "\n".join(
    f'resource "aws_s3_bucket" "b{i}" {{\n  bucket = "load-{i}"\n  acl    = "public-read"\n}}\n'
    f'resource "aws_security_group" "g{i}" {{\n  ingress {{\n    from_port   = 22\n    to_port     = 22\n'
    f'    protocol    = "tcp"\n    cidr_blocks = ["0.0.0.0/0"]\n  }}\n}}' for i in range(10))


def visitor(url: str, stop: float, samples: list, lock: threading.Lock) -> None:
    body = json.dumps({"code": CODE}).encode()
    headers = {"Content-Type": "application/json", "X-Access-Code": os.environ["ACCESS_CODE"]}
    while time.time() < stop:
        started, server = time.time(), None
        try:
            with urllib.request.urlopen(urllib.request.Request(url + "/api/scan", body, headers), timeout=90) as r:
                server, status = json.load(r)["server"]["instance"], r.status
        except urllib.error.HTTPError as error:
            status = error.code
            time.sleep(1)
        except OSError:
            status = 0
            time.sleep(1)
        with lock:
            samples.append((status, time.time() - started, server))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--users", type=int, default=16)
    parser.add_argument("--minutes", type=float, default=12)
    args = parser.parse_args()
    samples, lock, begin = [], threading.Lock(), time.time()
    stop = begin + args.minutes * 60
    for _ in range(args.users):
        threading.Thread(target=visitor, args=(args.url.rstrip("/"), stop, samples, lock), daemon=True).start()
    print("time      ok/s  median_s  p95_s  refused  failed  servers")
    while time.time() < stop:
        time.sleep(30)
        with lock:
            window, samples[:] = list(samples), []
        ok = sorted(s[1] for s in window if s[0] == 200)
        status = Counter(s[0] for s in window)
        failed = sum(n for code, n in status.items() if code not in (200, 429))
        median, p95 = (ok[len(ok) // 2], ok[int(len(ok) * 0.95)]) if ok else (0, 0)
        servers = len({s[2] for s in window if s[2]})
        print(f"{time.strftime('%H:%M:%S')}  {len(ok) / 30:4.1f}  {median:8.2f}  {p95:5.2f}  {status[429]:7d}  {failed:6d}  {servers:7d}",
              flush=True)


if __name__ == "__main__":
    main()
