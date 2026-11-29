#!/usr/bin/env bash
# Delete the whole A3 stack in reverse order (cleanup checklist in TEAM_PLAN.md).
#   bash cfn/delete.sh
# Empties the versioned S3 buckets first, because CloudFormation cannot delete
# a bucket that still has objects in it.
set -euo pipefail

export AWS_DEFAULT_REGION=us-east-1
PROJECT=${PROJECT:-logistics-poc}
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)

empty_bucket() {
  local b=$1 objs
  aws s3api head-bucket --bucket "$b" 2>/dev/null || return 0
  echo "Emptying s3://$b (all versions)"
  for kind in Versions DeleteMarkers; do
    while :; do
      objs=$(aws s3api list-object-versions --bucket "$b" --max-items 1000 \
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
    aws cloudformation wait stack-delete-complete --stack-name "$s"
    echo "  $s deleted"
  fi
}

delete_stack 5
delete_stack 4
empty_bucket "$PROJECT-imports-$ACCOUNT"
empty_bucket "$PROJECT-trail-$ACCOUNT"
delete_stack 3
delete_stack 2
delete_stack 1

echo
echo "All stacks deleted. Check the console for anything left over, then fill in the cost log:"
echo "  date, member, resources, start/stop time, lab budget before/after, cleanup done."
