# Detecting and repairing security misconfigurations in Terraform with a large language model

CS489 Cloud Computing, Phase 2, MSA University, supervised by Dr. Rabab Nabawy.
Team: Adham Hussain (220067), Moataz Mahmod (222781), Logine Tarek (243191).

The project takes security findings that Checkov and Trivy report on Terraform code and lets a
language model on Amazon Bedrock repair them in two ways:

- **Baseline:** one model call per finding.
- **Proposed:** an agent that can look up related resources and the AWS provider schema, must run
  the scanner on its own fix, and may take up to 10 steps or escalate to a person.

Both use the same model and settings, and the same independent checks decide whether a repair counts:
the code is valid, the resource was not deleted, no scanner warning was hidden, the finding is gone,
and `terraform validate` reports no new error.

## Results

358 test findings, three runs per approach, mean and standard deviation:

| | Baseline | Agent |
|---|---|---|
| Verified fix rate | 71.6 ± 0.7% | **83.4 ± 0.6%** |
| Finding gone, scanner check only | 80.0 ± 0.6% | 87.2 ± 0.9% |
| Repairs with new `terraform validate` errors | 30.0 ± 2.0 | 13.3 ± 3.1 |
| New findings introduced | 208 ± 3 | 199 ± 11 |
| Seconds per finding | 0.84 ± 0.01 | 6.29 ± 0.08 |
| Model cost per run | $0.09 | $0.56 |

The difference is 11.8 percentage points (95% interval 8.1 to 15.6). The files in `results/` are the output of the
run on 18 December 2026; every single repair is in the S3 bucket under `results/<method>/run<n>/results.jsonl`.

![Verified fix rate per benchmark and scanner](results/fix_rate_by_group.png)

## What runs where

![Architecture on AWS](docs/architecture.png)

The diagram is also available as an editable draw.io file: `docs/architecture.drawio`.

| Part | AWS service | Code |
|---|---|---|
| Dataset: download, scan, clean, split | ECS Fargate, image in ECR | `Dockerfile`, `src/iacrepair/dataset.py` |
| Experiments: baseline and agent, 3 runs each | EC2 worker in a private subnet | `experiment.py`, `baseline.py`, `agent.py`, `verify.py` |
| Summary of every finished run | Lambda, started by EventBridge | `lambda/summarise.py`, `summary.py` |
| Live demo page | Auto Scaling group behind a load balancer, 2 zones | `web.py`, `demo.py` |
| Data and results | S3 (`raw/`, `processed/`, `results/`) | `s3io.py` |
| Everything above, plus network, IAM and monitoring | CloudFormation | `infra/1-storage.yaml`, `infra/2-platform.yaml` |

## Set up and deploy

You need an AWS account with Amazon Bedrock access in `eu-north-1`. Open **CloudShell** in that
Region (AWS CLI, Docker and Python are already there), upload or clone this repository, then:

```bash
cd cs489-iac-security-repair
bash infra/deploy.sh storage      # S3 bucket and ECR repository
bash infra/deploy.sh code         # package the code for EC2 and Lambda
bash infra/deploy.sh image        # build and push the dataset container
bash infra/deploy.sh platform WebMin=0 Member1=<name> Member2=<name> Member3=<name>
bash infra/deploy.sh dataset      # run the dataset job on Fargate
```

No access keys are needed or stored anywhere: every server, container and function uses its own IAM role.

Image tags are fixed once they are pushed. After a change to the dataset code, choose a new tag for both
commands: `IMAGE_TAG=v2 bash infra/deploy.sh image` and `IMAGE_TAG=v2 bash infra/deploy.sh platform ...`.

## Reproduce the results

Open a shell on the worker (`EC2 > iacrepair-worker > Connect > Session Manager`) and run:

```bash
sudo iacrepair schema                                            # export the AWS provider schema once
sudo iacrepair experiment --method baseline --split dev          # small development run
sudo iacrepair experiment --method proposed --split dev
sudo systemd-run --unit=iacrepair-experiments bash /opt/iacrepair/infra/run_experiments.sh 0.15 0.60
```

The last command makes three test runs of each approach and then the comparison, and keeps running after you
close the shell. Follow it in CloudWatch Logs (`/iacrepair/worker`) or stop it with
`sudo systemctl stop iacrepair-experiments`. It skips findings that are already in `partial.jsonl`, so to start
again from zero, first delete `results/baseline/` and `results/proposed/`.

The two numbers are the model's input and output price in US dollars per million tokens.

| Result | Command | Output in S3 |
|---|---|---|
| Dataset statistics (Tables I and II) | `bash infra/deploy.sh dataset` | `processed/stats.json` |
| One run | `sudo iacrepair experiment --method <baseline\|proposed> --run <n>` | `results/<method>/run<n>/` |
| Comparison (Tables V and VI) | `sudo iacrepair report --price-in 0.15 --price-out 0.60` | `results/summary/comparison.json`, `.md` |
| Reasons for failed repairs, side effects, invented values (Section VII) | same command | `details` in `results/summary/comparison.json` |
| Graphs (Fig. 2 and 3) | same command | `results/summary/*.png` |
| Scaling under load (Fig. 4) | `ACCESS_CODE=... python3 infra/loadtest.py http://<load balancer> --minutes 14 > loadtest.txt` | copy it to `results/loadtest/loadtest.txt`; `iacrepair report` then draws `results/summary/scaling.png` |

Fixed for every run: benchmark commits, random seed 489, temperature 0, Checkov 3.2.510, Trivy 0.69.3,
Terraform 1.9.8 and AWS provider 3.76.1. The language model itself can still vary slightly between runs,
which is why each approach is run three times.

`archive/first-attempt/` in the bucket holds a first attempt that we stopped: the parallel processes shared one
S3 connection, which caused connection errors. Each process now has its own connection. Prompts, tools and checks
did not change, all six runs were started again, and the archived files are not part of the results.

## Live demo page

The page needs the dataset, so run the dataset job first. Start two web servers about five minutes before you need
them, then open the address that the second command prints:

```bash
aws autoscaling update-auto-scaling-group --auto-scaling-group-name iacrepair-web --min-size 2 --desired-capacity 2
aws cloudformation describe-stacks --stack-name iacrepair-platform --query "Stacks[0].Outputs[?OutputKey=='WebAddress'].OutputValue" --output text
```

The page asks for an access code before it spends AI budget. Read it from Secrets Manager
(`iacrepair/access-code`); it is not stored in this repository.

## Tests

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest
PYTHONPATH=src pytest
```

## Stop or remove everything

```bash
aws autoscaling update-auto-scaling-group --auto-scaling-group-name iacrepair-web --min-size 0 --desired-capacity 0   # no web servers
aws ec2 stop-instances --instance-ids <worker id>                  # the worker also stops itself after an idle hour
aws cloudformation delete-stack --stack-name iacrepair-platform    # removes servers and network
```

`deploy.sh platform` keeps every setting that you do not give. It always takes the newest Amazon Linux image, so it can
replace the worker when Amazon has published a new one. All data is in S3, so nothing is lost.

The bucket is kept on purpose, so the results survive. Delete it by hand when it is no longer needed.

## Data sources

[TerraGoat](https://github.com/bridgecrewio/terragoat) at commit `729f8da` and
[KaiMonkey](https://github.com/tenable/KaiMonkey) at commit `3feb0bf`, both under Apache License 2.0.
They are deliberately insecure examples: never deploy them.
