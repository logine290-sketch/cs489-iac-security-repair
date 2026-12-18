#!/bin/bash
# Creates or updates everything in AWS. Run it in CloudShell from the repository folder:
#   bash infra/deploy.sh storage                 bucket and container registry
#   bash infra/deploy.sh code                    package the code and upload it
#   bash infra/deploy.sh image                   build and push the dataset container
#   bash infra/deploy.sh platform [Key=Value]    network, servers, IAM, monitoring
#   bash infra/deploy.sh dataset                 run the dataset container on Fargate
set -euo pipefail
export AWS_PAGER=""
REGION=${AWS_REGION:-eu-north-1}
cd "$(dirname "$0")/.."

output() { aws cloudformation describe-stacks --region "$REGION" --stack-name "$1" \
  --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text; }

storage() {
  aws cloudformation deploy --region "$REGION" --stack-name iacrepair-storage --template-file infra/1-storage.yaml
}

code() {
  local bucket work; bucket=$(output iacrepair-storage BucketName); work=$(mktemp -d)
  python3 - "$work" <<'EOF'
import sys, zipfile
from pathlib import Path
out = Path(sys.argv[1])
with zipfile.ZipFile(out / "iacrepair.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for p in [Path("requirements.txt"), *Path("src").rglob("*"), *Path("infra").glob("*.sh")]:
        if p.is_file() and "__pycache__" not in p.parts:
            z.write(p)
with zipfile.ZipFile(out / "summary-lambda.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.write("lambda/summarise.py", "summarise.py")
    for name in ("__init__.py", "summary.py"):
        z.write(f"src/iacrepair/{name}", f"iacrepair/{name}")
EOF
  aws s3 cp "$work" "s3://$bucket/code/" --recursive --region "$REGION"
  rm -rf "$work"
}

image() {
  local uri; uri=$(output iacrepair-storage RepositoryUri)
  aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "${uri%%/*}"
  docker build --platform linux/amd64 -t "$uri:${IMAGE_TAG:-v1}" .
  docker push "$uri:${IMAGE_TAG:-v1}"
}

platform() {
  # These roles belong to AWS services; creating them again is harmless.
  for service in ecs.amazonaws.com events.amazonaws.com; do
    aws iam create-service-linked-role --aws-service-name "$service" >/dev/null 2>&1 || true
  done
  aws cloudformation deploy --region "$REGION" --stack-name iacrepair-platform \
    --template-file infra/2-platform.yaml --s3-bucket "$(output iacrepair-storage BucketName)" --s3-prefix code/templates \
    --capabilities CAPABILITY_NAMED_IAM --parameter-overrides \
    "Bucket=$(output iacrepair-storage BucketName)" "RepositoryUri=$(output iacrepair-storage RepositoryUri)" \
    ${IMAGE_TAG:+"ImageTag=$IMAGE_TAG"} "$@"  # settings that are not given keep their current value
}

dataset() {
  local subnets group task
  subnets=$(output iacrepair-platform PrivateSubnets); group=$(output iacrepair-platform WorkerSecurityGroupId)
  task=$(aws ecs run-task --region "$REGION" --cluster iacrepair --task-definition iacrepair-dataset --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$subnets],securityGroups=[$group],assignPublicIp=DISABLED}" \
    --query 'tasks[0].taskArn' --output text)
  echo "started $task"
  aws ecs wait tasks-stopped --region "$REGION" --cluster iacrepair --tasks "$task"
  aws ecs describe-tasks --region "$REGION" --cluster iacrepair --tasks "$task" \
    --query 'tasks[0].[stoppedReason,containers[0].exitCode]' --output text
}

command=$1; shift
"$command" "$@"
