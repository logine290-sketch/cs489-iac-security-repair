#!/bin/bash
# Runs on the EC2 worker: three runs of each approach over the test set, then the comparison.
#   sudo bash /opt/iacrepair/infra/run_experiments.sh <input price> <output price>
# Prices are USD per million tokens. An interrupted run continues where it stopped.
set -euo pipefail
exec >> /var/log/iacrepair/experiment.log 2>&1

for run in 1 2 3; do
  for method in baseline proposed; do
    iacrepair experiment --method "$method" --run "$run"
  done
done
iacrepair report --price-in "$1" --price-out "$2"
