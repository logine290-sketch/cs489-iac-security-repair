#!/bin/bash
# Prepares an Amazon Linux 2023 server. Called by the EC2 user data.
#   bootstrap.sh <worker|web> <region> <bucket> <model id>
# AWS permissions come from the instance profile; no keys are stored on the server.
set -euxo pipefail
ROLE=$1 REGION=$2 BUCKET=$3 MODEL=$4
APP=/opt/iacrepair
chmod -R a+rX "$APP"

dnf install -y python3.12 python3.12-pip amazon-cloudwatch-agent
bash "$APP/infra/install_tools.sh" trivy terraform

useradd --system --home-dir /var/lib/iacrepair --shell /sbin/nologin iacrepair || true
mkdir -p /var/lib/iacrepair/plugins /var/log/iacrepair
chown -R iacrepair:iacrepair /var/lib/iacrepair /var/log/iacrepair

python3.12 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --quiet --no-cache-dir -r "$APP/requirements.txt"

cat > /etc/iacrepair.env <<EOF
AWS_REGION=$REGION
AWS_DEFAULT_REGION=$REGION
IACREPAIR_BUCKET=$BUCKET
IACREPAIR_MODEL=$MODEL
IACREPAIR_ACCESS_SECRET=iacrepair/access-code
IACREPAIR_WORK=/var/lib/iacrepair
IACREPAIR_TF_CACHE=/var/lib/iacrepair
TF_PLUGIN_CACHE_DIR=/var/lib/iacrepair/plugins
HOME=/var/lib/iacrepair
PYTHONPATH=$APP/src
PATH=$APP/venv/bin:/usr/local/bin:/usr/bin:/bin
LOG_LEVEL=ERROR
EOF

# `iacrepair experiment --method baseline --run 1` runs a module as the service user.
# setpriv, not sudo: sudo opens a login session, and stopping a service would leave the run alive.
cat > /usr/local/bin/iacrepair <<'EOF'
#!/bin/bash
module=$1; shift
cd /var/lib/iacrepair
exec setpriv --reuid=iacrepair --regid=iacrepair --init-groups env -i $(cat /etc/iacrepair.env) python -m "iacrepair.$module" "$@"
EOF
chmod 755 /usr/local/bin/iacrepair

# Application and setup logs go to CloudWatch Logs.
cat > /opt/aws/amazon-cloudwatch-agent/etc/iacrepair.json <<EOF
{"agent": {"region": "$REGION"},
 "logs": {"logs_collected": {"files": {"collect_list": [
   {"file_path": "/var/log/iacrepair/*.log", "log_group_name": "/iacrepair/$ROLE", "log_stream_name": "{instance_id}/app"},
   {"file_path": "/var/log/iacrepair-setup.log", "log_group_name": "/iacrepair/$ROLE", "log_stream_name": "{instance_id}/setup"}
 ]}}}}
EOF
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s \
  -c file:/opt/aws/amazon-cloudwatch-agent/etc/iacrepair.json

if [ "$ROLE" = web ]; then
  iacrepair demo --prepare   # downloads the benchmarks and the Terraform provider before the first visitor
  cat > /etc/systemd/system/iacrepair-web.service <<EOF
[Unit]
Description=Terraform security repair web page
After=network-online.target
[Service]
User=iacrepair
EnvironmentFile=/etc/iacrepair.env
WorkingDirectory=/var/lib/iacrepair
ExecStart=$APP/venv/bin/gunicorn --bind 0.0.0.0:8080 --workers 2 --threads 12 --timeout 120 iacrepair.web:app
StandardOutput=append:/var/log/iacrepair/web.log
StandardError=append:/var/log/iacrepair/web.log
Restart=always
[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now iacrepair-web
fi
echo "setup of $ROLE finished"
