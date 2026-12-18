"""Web page for the live demo. Runs on the Auto Scaling group behind the load balancer.

GET  /                page
GET  /health          load balancer health check
GET  /api/overview    dataset and result tables
GET  /graphs/<name>   result graphs
GET  /api/findings    findings that can be repaired
POST /api/scan        scan pasted Terraform code (CPU work, used for the load test)
POST /api/repair      start a repair; returns a job id
GET  /api/jobs/<id>   state of a repair
The POST routes need the access code that is kept in Secrets Manager.
"""
from __future__ import annotations

import hmac
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path

import boto3
from flask import Flask, Response, abort, jsonify, render_template, request

from . import config, s3io
from .demo import job_key
from .experiment import METHODS, metadata
from .hcl import HclError, blocks
from .scanners import scan

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("iacrepair.web")

_scan_queue = threading.BoundedSemaphore(6)   # more than this is refused, so /health always answers
_one_scan = threading.Lock()                  # Checkov keeps global state: one scan at a time per process
_repairs: list[subprocess.Popen] = []
MAX_REPAIRS = 2
GRAPHS = ("fix_rate.png", "fix_rate_by_group.png", "scaling.png")


@lru_cache(maxsize=1)
def _server() -> dict:
    return {"instance": metadata("instance-id"), "zone": metadata("placement/availability-zone")}


@lru_cache(maxsize=1)
def _access_code() -> str:
    client = boto3.client("secretsmanager", region_name=config.REGION)
    return client.get_secret_value(SecretId=os.environ["IACREPAIR_ACCESS_SECRET"])["SecretString"]


def _refused():
    given = request.headers.get("X-Access-Code", "")
    if not hmac.compare_digest(given.encode(), _access_code().encode()):
        return jsonify(error="Wrong or missing access code."), 403
    return None


@lru_cache(maxsize=1)
def _findings() -> list[dict]:
    return s3io.get_json("processed/test_findings.json")


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/health")
def health():
    return jsonify(status="ok", **_server())


@app.get("/api/overview")
def overview():
    table = s3io.get_json("results/summary/comparison.json") if s3io.exists("results/summary/comparison.json") else None
    return jsonify(server=_server(), dataset=s3io.get_json("processed/stats.json"), comparison=table, model=config.MODEL_ID)


@app.get("/graphs/<name>")
def graph(name: str):
    if name not in GRAPHS or not s3io.exists(f"results/summary/{name}"):
        abort(404)
    return Response(s3io.get_bytes(f"results/summary/{name}"), mimetype="image/png")


@app.get("/api/findings")
def findings():
    fields = ("id", "project", "scanner", "rule_id", "title", "severity", "file", "resource", "code")
    return jsonify([{name: f[name] for name in fields} for f in _findings()])


@app.post("/api/scan")
def scan_code():
    if (refused := _refused()):
        return refused
    code = str((request.get_json(silent=True) or {}).get("code", ""))
    try:
        if not blocks(code):
            raise HclError("no Terraform block found")
    except HclError as error:
        return jsonify(error=f"This is not valid Terraform: {error}"), 400
    if not _scan_queue.acquire(blocking=False):
        return jsonify(error="This server is busy, try again."), 429
    try:
        started = time.monotonic()
        with _one_scan, tempfile.TemporaryDirectory(prefix="scan-") as tmp:
            Path(tmp, "main.tf").write_text(code, encoding="utf-8")
            found = [f.to_dict() for name in ("checkov", "trivy") for f in scan(name, Path(tmp))]
        seconds = round(time.monotonic() - started, 2)
        log.info("scan findings=%d seconds=%.2f", len(found), seconds)
        return jsonify(findings=found, seconds=seconds, server=_server())
    finally:
        _scan_queue.release()


@app.post("/api/repair")
def start_repair():
    if (refused := _refused()):
        return refused
    body = request.get_json(silent=True) or {}
    method, finding = body.get("method"), body.get("finding")
    if method not in METHODS or finding not in {f["id"] for f in _findings()}:
        return jsonify(error="Unknown method or finding."), 400
    _repairs[:] = [p for p in _repairs if p.poll() is None]
    if len(_repairs) >= MAX_REPAIRS:
        return jsonify(error="This server already runs two repairs, try again."), 429
    job = uuid.uuid4().hex
    s3io.put_json(job_key(job), {"state": "running", "method": method})
    _repairs.append(subprocess.Popen([sys.executable, "-m", "iacrepair.demo", job, method, finding]))
    log.info("repair job=%s method=%s finding=%s", job, method, finding)
    return jsonify(job=job, server=_server()), 202


@app.get("/api/jobs/<job>")
def job_state(job: str):
    if not re.fullmatch(r"[0-9a-f]{32}", job) or not s3io.exists(job_key(job)):
        return jsonify(error="Unknown job."), 404
    return jsonify(s3io.get_json(job_key(job)))
