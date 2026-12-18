"""Settings shared by the dataset job, the experiments and the web app.

Everything comes from environment variables. AWS credentials always come from the
attached IAM role (EC2 instance profile, ECS task role or Lambda role), never from here.
"""
from __future__ import annotations

import os

REGION = os.environ.get("AWS_REGION", "eu-north-1")
BUCKET = os.environ.get("IACREPAIR_BUCKET", "")
MODEL_ID = os.environ.get("IACREPAIR_MODEL", "qwen.qwen3-coder-30b-a3b-v1:0")

TEMPERATURE = 0.0
MAX_TOKENS = 3000
MAX_AGENT_STEPS = 10
SEED = 489
DEV_SHARE = 0.20

TERRAFORM_VERSION = "1.9.8"
AWS_PROVIDER_VERSION = "3.76.1"
TRIVY_VERSION = "0.69.3"

# Benchmarks, pinned to exact commits so every run sees the same files.
SOURCES = {
    "terragoat": {
        "repo": "bridgecrewio/terragoat",
        "commit": "729f8da62c6a85ce4af5ad3d123de97776d954c4",
        "root": "terraform/aws",
    },
    "kaimonkey": {
        "repo": "tenable/KaiMonkey",
        "commit": "3feb0bf1a5ab81a79f225407a5ed16db3acd59a4",
        "root": "terraform/aws",
    },
}
