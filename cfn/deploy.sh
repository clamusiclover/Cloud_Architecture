#!/usr/bin/env bash
# Deploy the whole A3 Learner Lab stack (5 CloudFormation stacks, in order).
# Run from the repo root in AWS CloudShell or Git Bash with the Learner Lab credentials loaded:
#   bash cfn/deploy.sh
# Optional environment variables (you are prompted for anything missing):
#   DB_PASSWORD   RDS master password, letters and digits only, 8+ chars
#   ALERT_EMAIL   email for SNS alerts (empty = no subscription)
#   TEAM_IP_CIDR  your IP for SSH, e.g. 203.0.113.10/32 (detected automatically)
#   ENABLE_CLOUDTRAIL=false   if the lecturer has not allowed CloudTrail
#   ONLY="1 2"    deploy only these stacks (e.g. to test your own part)
set -euo pipefail

export AWS_DEFAULT_REGION=us-east-1
PROJECT=${PROJECT:-logistics-poc}
ONLY=${ONLY:-"1 2 3 4 5"}
cd "$(dirname "$0")/.."

want() { [[ " $ONLY " == *" $1 "* ]]; }

deploy() {  # deploy <n> <file> <owner> [Key=Value ...]
  local n=$1 file=$2 owner=$3; shift 3
  echo; echo "=== Stack $n: $PROJECT-$n ($file) ==="
  aws cloudformation deploy \
    --stack-name "$PROJECT-$n" \
    --template-file "cfn/$file" \
    --no-fail-on-empty-changeset \
    --tags Project=CT141-S04 Owner="$owner" \
    --parameter-overrides ProjectName="$PROJECT" "$@"
}

output() {  # output <stack> <OutputKey>
  aws cloudformation describe-stacks --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}

aws sts get-caller-identity --query Account --output text >/dev/null \
  || { echo "No AWS credentials. Start the Learner Lab and load its credentials first."; exit 1; }

if want 2 || want 4; then
  if [[ -z "${DB_PASSWORD:-}" ]]; then
    read -rsp "RDS master password (letters and digits, 8+ chars): " DB_PASSWORD; echo
  fi
fi

if want 1; then
  TEAM_IP_CIDR=${TEAM_IP_CIDR:-"$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')/32"}
  echo "SSH will be allowed from $TEAM_IP_CIDR"
  deploy 1 1-network.yaml member1 TeamIpCidr="$TEAM_IP_CIDR"
fi

want 2 && deploy 2 2-data.yaml member2 DBPassword="$DB_PASSWORD"

if want 3; then
  if [[ -z "${ALERT_EMAIL+x}" ]]; then read -rp "Email for SNS alerts (empty to skip): " ALERT_EMAIL; fi
  deploy 3 3-events.yaml member3 AlertEmail="${ALERT_EMAIL}" EnableCloudTrail="${ENABLE_CLOUDTRAIL:-true}"
fi

if want 4; then
  BUCKET=$(output "$PROJECT-3" ImportsBucketName)
  echo; echo "=== Uploading the app (last commit, git archive) to s3://$BUCKET/app/ ==="
  ZIP=$(mktemp -d)/logistics-tracker.zip
  git archive --format=zip -o "$ZIP" HEAD -- app scripts sample_data sql requirements.txt run.py
  aws s3 cp "$ZIP" "s3://$BUCKET/app/logistics-tracker.zip"
  deploy 4 4-compute.yaml member1 DBPassword="$DB_PASSWORD"
fi

want 5 && deploy 5 5-monitoring.yaml member3

echo
echo "Done."
if want 4 || want 5; then
  echo "App URL (allow ~5 min for first boot): $(output "$PROJECT-4" AppUrl 2>/dev/null || true)"
fi
want 5 && echo "Dashboard: $(output "$PROJECT-5" DashboardUrl)"
if want 3; then
  echo "Import bucket: s3://$(output "$PROJECT-3" ImportsBucketName)/raw/  (upload a depot CSV here)"
fi
echo "Remember: run 'bash cfn/delete.sh' at the end of the session."
