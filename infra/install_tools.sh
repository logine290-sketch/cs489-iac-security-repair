#!/bin/bash
# Installs the pinned Trivy and Terraform versions after checking their SHA-256 sums.
# Used by the EC2 servers (bootstrap.sh) and by the dataset container (Dockerfile).
#   install_tools.sh trivy [terraform]
set -euo pipefail

TRIVY_VERSION=0.69.3
TRIVY_SHA256=1816b632dfe529869c740c0913e36bd1629cb7688bd5634f4a858c1d57c88b75
TERRAFORM_VERSION=1.9.8
TERRAFORM_SHA256=186e0145f5e5f2eb97cbd785bc78f21bae4ef15119349f6ad4fa535b83b10df8

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

fetch() {  # url, sha256, file
  python3 -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$1" "$work/$3"
  echo "$2  $work/$3" | sha256sum --check --quiet
}

for tool in "$@"; do
  case "$tool" in
    trivy)
      fetch "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" "$TRIVY_SHA256" trivy.tgz
      tar -xzf "$work/trivy.tgz" -C /usr/local/bin trivy ;;
    terraform)
      fetch "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip" "$TERRAFORM_SHA256" terraform.zip
      python3 -m zipfile -e "$work/terraform.zip" "$work/tf"
      install -m 0755 "$work/tf/terraform" /usr/local/bin/terraform ;;
    *) echo "unknown tool $tool" >&2; exit 1 ;;
  esac
  echo "installed $tool"
done
