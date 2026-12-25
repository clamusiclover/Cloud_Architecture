#!/usr/bin/env bash
# Test the backups (R24, every 3 months): restore the database to a chosen second in a temporary copy,
# compare every row of the history with the live database, and delete the copy again.
#   bash cfn/restore-test.sh                        restores to 10 minutes ago
#   bash cfn/restore-test.sh 2026-12-25T08:30:00Z   restores to this time (UTC)
# Choose a time when nobody was saving. It takes about 15 minutes, and the copy costs about $0.02 an hour.
# The live database is only read.
set -euo pipefail
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1
PROJECT=${PROJECT:-logistics-poc}
COPY=$PROJECT-restore-test
UNTIL=${1:-$(date -u -d '10 minutes ago' +%Y-%m-%dT%H:%M:%SZ)}
START=$(date +%s)

db() { aws rds describe-db-instances --db-instance-identifier "$1" --query "DBInstances[0].$2" --output text; }
minutes() { echo "$(( ($(date +%s) - START) / 60 )) min"; }
delete_copy() {
  aws rds delete-db-instance --db-instance-identifier "$COPY" --skip-final-snapshot --delete-automated-backups \
    --query DBInstance.DBInstanceStatus --output text
}

if db "$COPY" DBInstanceStatus >/dev/null 2>&1; then
  echo "A copy from an earlier test is still there. Deleting it first ..."
  delete_copy || true
  aws rds wait db-instance-deleted --db-instance-identifier "$COPY"
fi

echo "Restoring $PROJECT-db to $UNTIL in $COPY ..."
aws rds restore-db-instance-to-point-in-time \
  --source-db-instance-identifier "$PROJECT-db" --target-db-instance-identifier "$COPY" --restore-time "$UNTIL" \
  --db-instance-class db.t3.micro --no-multi-az --no-publicly-accessible \
  --db-subnet-group-name "$(db "$PROJECT-db" DBSubnetGroup.DBSubnetGroupName)" \
  --vpc-security-group-ids "$(db "$PROJECT-db" 'VpcSecurityGroups[0].VpcSecurityGroupId')" \
  --tags Key=Project,Value=CT141-S04 --query DBInstance.DBInstanceStatus --output text
trap 'echo "Deleting the copy ..."; delete_copy' EXIT      # also after an error, so that it never keeps costing money

until [[ "$(db "$COPY" DBInstanceStatus)" == available ]]; do
  sleep 30
  echo "  $(date +%T) $(db "$COPY" DBInstanceStatus) ($(minutes))"
done
echo "The copy is ready after $(minutes)."

SERVER=$(aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names "$PROJECT-asg" \
  --query "AutoScalingGroups[0].Instances[?LifecycleState=='InService'] | [0].InstanceId" --output text)
COMMAND=$(aws ssm send-command --instance-ids "$SERVER" --document-name AWS-RunShellScript --query Command.CommandId --output text \
  --parameters "commands=[\"cd /opt/logitrack && .venv/bin/flask --app run check-restore $(db "$COPY" Endpoint.Address) $UNTIL\"]")
aws ssm wait command-executed --command-id "$COMMAND" --instance-id "$SERVER" || true
aws ssm get-command-invocation --command-id "$COMMAND" --instance-id "$SERVER" \
  --query '[StandardOutputContent, StandardErrorContent]' --output text
[[ "$(aws ssm get-command-invocation --command-id "$COMMAND" --instance-id "$SERVER" --query Status --output text)" == Success ]]
