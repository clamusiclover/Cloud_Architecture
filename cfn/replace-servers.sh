#!/usr/bin/env bash
# Replace the app servers one at a time, so that they run the code that was uploaded last:
#   ONLY=4 bash cfn/deploy.sh && bash cfn/replace-servers.sh
# The Learner Lab blocks "aws autoscaling start-instance-refresh", so this ends each old server and waits
# until Auto Scaling's replacement is healthy. No data is on the servers. It takes about 5 minutes.
set -uo pipefail
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1
GROUP=${PROJECT:-logistics-poc}-asg

group() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$GROUP" --query "AutoScalingGroups[0].$1" --output text; }
healthy_without() {  # number of healthy servers, not counting the one that is leaving
  aws elbv2 describe-target-health --target-group-arn "$TARGETS" \
    --query "TargetHealthDescriptions[?TargetHealth.State=='healthy'].Target.Id" --output text | tr '\t' '\n' | grep -v "$1" | grep -c '^i-'
}

TARGETS=$(group 'TargetGroupARNs[0]') && OLD=$(group 'Instances[].InstanceId') && WANT=$(group DesiredCapacity) \
  || { echo "Cannot read $GROUP. Is the lab started and stack 4 deployed?"; exit 1; }
echo "Old servers: $OLD"
for ID in $OLD; do
  echo "Replacing $ID ..."
  aws autoscaling terminate-instance-in-auto-scaling-group --instance-id "$ID" --no-should-decrement-desired-capacity \
    --query Activity.StatusCode --output text || { echo "STOPPED: could not end $ID"; exit 1; }
  TRY=0 N=0
  while [ "$N" -lt "$WANT" ]; do
    TRY=$((TRY + 1))
    [ "$TRY" -gt 60 ] && { echo "STOPPED: no healthy replacement after 15 minutes"; exit 1; }
    sleep 15
    N=$(healthy_without "$ID")
    echo "  $(date +%T) healthy servers: $N of $WANT"
  done
done
echo "ALL REPLACED"
