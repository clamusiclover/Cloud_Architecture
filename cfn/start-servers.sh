#!/usr/bin/env bash
# Open the app faster after you started the lab:   bash cfn/start-servers.sh
# No server can start while the lab is closed, and after many failed tries Auto Scaling tries only every
# 32 minutes. Setting the group to 0 and back makes it try at once. Safe to repeat: if servers are already
# there, it changes nothing and only waits until they are healthy. The data is in the database, not on them.
set -uo pipefail
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1
GROUP=${PROJECT:-logistics-poc}-asg
WANT=2   # MinSize in 4-compute.yaml

group() { aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$GROUP" --query "AutoScalingGroups[0].$1" --output text; }
resize() {
  aws autoscaling update-auto-scaling-group --auto-scaling-group-name "$GROUP" --min-size "$1" --desired-capacity "$1" \
    || { echo "STOPPED: could not set $GROUP to $1 servers. Run this script again."; exit 1; }
}

TARGETS=$(group 'TargetGroupARNs[0]') || TARGETS=None
[ "$TARGETS" = None ] && { echo "Cannot read $GROUP. Is the lab started and stack 4 deployed?"; exit 1; }
SERVERS=$(group 'Instances[].InstanceId') || exit 1
if [ -z "$SERVERS" ] || [ "$SERVERS" = None ]; then
  echo "$(date +%T) No servers are running. Starting $WANT ..."
  resize 0
  sleep 5
  resize "$WANT"
else
  echo "$(date +%T) Servers are already there: $SERVERS"
fi

for _ in $(seq 40); do   # at most 10 minutes
  N=$(aws elbv2 describe-target-health --target-group-arn "$TARGETS" \
    --query "length(TargetHealthDescriptions[?TargetHealth.State=='healthy'])" --output text)
  echo "  $(date +%T) healthy servers: $N of $WANT"
  [ "${N:-0}" -ge "$WANT" ] && { echo "THE APP IS OPEN"; exit 0; }
  sleep 15
done
echo "STOPPED: the servers are not healthy after 10 minutes"
exit 1
