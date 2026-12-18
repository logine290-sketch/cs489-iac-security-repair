"""Lambda: summarise an experiment run as soon as its results arrive in S3.

Trigger   EventBridge "Object Created" for results/**/run<N>/results.jsonl
Output    results/summary/runs/<name>.json and CloudWatch metrics (test runs only)
"""
import json
import logging
import re

import boto3

from iacrepair.summary import summarise

log = logging.getLogger()
log.setLevel(logging.INFO)
s3 = boto3.client("s3")
cloudwatch = boto3.client("cloudwatch")

KEY = re.compile(r"^results/(?P<folder>.+)/run(?P<run>\d+)/results\.jsonl$")
METRICS = {"VerifiedFixRate": "verified_fix_rate", "NewFindings": "new_findings", "MeanSeconds": "mean_seconds"}


def handler(event, context):
    bucket, key = event["detail"]["bucket"]["name"], event["detail"]["object"]["key"]
    match = KEY.match(key)
    if not match:
        log.info("ignored %s", key)
        return {"ignored": key}

    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8")
    records = [json.loads(line) for line in body.splitlines() if line]
    folder, run = match["folder"], match["run"]
    summary = {"source": key, "method": folder, "run": int(run), **summarise(records)}
    target = f"results/summary/runs/{folder.replace('/', '_')}_run{run}.json"
    s3.put_object(Bucket=bucket, Key=target, Body=json.dumps(summary, indent=1), ContentType="application/json")

    if folder in ("baseline", "proposed"):  # dev runs are for tuning, so they stay off the dashboard
        cloudwatch.put_metric_data(Namespace="IaCRepair", MetricData=[
            {"MetricName": name, "Value": summary[field],
             "Dimensions": [{"Name": "Method", "Value": folder}, {"Name": "Run", "Value": run}]}
            for name, field in METRICS.items()])
    log.info("summary %s", json.dumps(summary))
    return summary
