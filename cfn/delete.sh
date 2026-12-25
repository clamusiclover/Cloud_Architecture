#!/usr/bin/env bash
# Delete the whole A3 stack in reverse order (cleanup checklist in TEAM_PLAN.md).
#   bash cfn/delete.sh                  every session: stacks 5 -> 1, KMS key kept
#   DELETE_KMS=true bash cfn/delete.sh  final cleanup: also stack 0 (key deleted after 7 days)
# Empties the versioned S3 buckets and the AWS Backup vault first, because
# CloudFormation cannot delete a bucket or vault that still holds anything.
# The stretch read replica (stack 6, us-west-2) is deleted first: deleting the
# primary while it exists would leave the replica behind as a standalone database.
set -euo pipefail

export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1   # the AWS CLI prefers AWS_REGION if both are set
in_oregon() { AWS_REGION=us-west-2 AWS_DEFAULT_REGION=us-west-2 "$@"; }
PROJECT=${PROJECT:-logistics-poc}
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)

empty_bucket() {
  local b=$1 objs
  aws s3api head-bucket --bucket "$b" 2>/dev/null || return 0
  echo "Emptying s3://$b (all versions)"
  for kind in Versions DeleteMarkers; do
    while :; do
      objs=$(aws s3api list-object-versions --bucket "$b" --max-items 100 \
        --query "$kind[].{Key:Key,VersionId:VersionId}" --output json)
      [[ "$objs" == "null" || "$objs" == "[]" ]] && break
      aws s3api delete-objects --bucket "$b" --delete "{\"Objects\":$objs,\"Quiet\":true}" >/dev/null
    done
  done
}

delete_stack() {
  local s="$PROJECT-$1"
  if aws cloudformation describe-stacks --stack-name "$s" >/dev/null 2>&1; then
    echo "Deleting $s ..."
    aws cloudformation delete-stack --stack-name "$s"
    aws cloudformation wait stack-delete-complete --stack-name "$s" && echo "  $s deleted"
  fi
}

empty_vault() {
  local v=$1 arns
  aws backup describe-backup-vault --backup-vault-name "$v" >/dev/null 2>&1 || return 0
  echo "Deleting recovery points in backup vault $v"
  arns=$(aws backup list-recovery-points-by-backup-vault --backup-vault-name "$v" \
    --query 'RecoveryPoints[].RecoveryPointArn' --output text)
  for a in $arns; do
    aws backup delete-recovery-point --backup-vault-name "$v" --recovery-point-arn "$a"
  done
  # Deletion is asynchronous: wait until the vault is empty.
  while [[ "$(aws backup list-recovery-points-by-backup-vault --backup-vault-name "$v" \
      --query 'length(RecoveryPoints)' --output text)" != "0" ]]; do sleep 10; done
}

delete_events_stack() {
  empty_bucket "$PROJECT-imports-$ACCOUNT"
  empty_bucket "$PROJECT-trail-$ACCOUNT"
  delete_stack 3
}

in_oregon delete_stack 6

# A copy that a restore test left behind would keep the network of stack 2 in use
if aws rds delete-db-instance --db-instance-identifier "$PROJECT-restore-test" --skip-final-snapshot \
    --delete-automated-backups >/dev/null 2>&1; then echo "Deleting the copy of the last restore test"; fi

empty_vault "$PROJECT-vault"
delete_stack 5
delete_stack 4
# CloudTrail can write one more file after its bucket is emptied. The first try still
# deletes the trail itself, so the bucket stays empty for the second try.
delete_events_stack || delete_events_stack
aws rds wait db-instance-deleted --db-instance-identifier "$PROJECT-restore-test"
delete_stack 2
delete_stack 1

# Secrets Manager: CloudFormation may leave the deleted DB secret in its recovery
# window. Remove any such leftover for good (best effort).
for arn in $(aws secretsmanager list-secrets --include-planned-deletion \
    --filters Key=tag-key,Values=Project Key=tag-value,Values=CT141-S04 \
    --query 'SecretList[?DeletedDate!=`null`].ARN' --output text 2>/dev/null); do
  aws secretsmanager delete-secret --secret-id "$arn" --force-delete-without-recovery >/dev/null 2>&1 \
    && echo "Secret $arn deleted for good" || true
done

if [[ "${DELETE_KMS:-false}" == "true" ]]; then
  delete_stack 0
  in_oregon delete_stack 0
  echo "KMS keys scheduled for deletion in 7 days (no further charge once deleted)."
else
  echo "KMS key stack $PROJECT-0 kept for the next session (about \$1 a month per Region it exists in)."
fi

echo
echo "All stacks deleted. Check the console for anything left over, then fill in the cost log:"
echo "  date, member, resources, start/stop time, lab budget before/after, cleanup done."
