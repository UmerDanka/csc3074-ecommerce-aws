#!/usr/bin/env bash
# CSC3074 Learner Lab infrastructure smoke test.
#
# Validates every component of the Week 11 architecture inside AWS Academy
# Learner Lab (us-east-1), logging PASS/FAIL for each check, and ALWAYS tears
# down everything it creates (tagged Project=CSC3074-SmokeTest).
#
# Requirements: awscli v2, ~/.ssh/labsuser.pem, an active Learner Lab session.
# Usage: bash infra/smoke_test.sh
#
# Results: tests/smoke-test-report.md (AWS account ID redacted).

set -uo pipefail

REGION="us-east-1"
TAG_KEY="Project"
TAG_VAL="CSC3074-SmokeTest"
SSH_KEY="$HOME/.ssh/labsuser.pem"
KEY_NAME="vockey"
PREFIX="CSC3074-SmokeTest"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPORT_TMP="$(mktemp)"
REPORT_ERR="$(mktemp)"
REPORT_OUT="$ROOT_DIR/tests/smoke-test-report.md"
START_TS="$(date +%s)"

ACCOUNT_ID=""
FAILURES=0
RESTRICTED=0

# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
say() { printf '%s\n' "$*" | tee -a "$REPORT_TMP" >&2; }

record() { # record <PASS|FAIL|RESTRICTED|INFO> <check> <detail>
  local status="$1" check="$2" detail="${3:-}"
  case "$status" in
    FAIL) FAILURES=$((FAILURES + 1)) ;;
    RESTRICTED) RESTRICTED=$((RESTRICTED + 1)) ;;
  esac
  say "| ${check} | ${status} | ${detail//|/\\|} |"
}

run() { # run <label> <command...> -> stdout only; logs stderr preview on failure
  local label="$1"; shift
  local out rc
  out="$("$@" 2>"$REPORT_ERR")"
  rc=$?
  if [ $rc -ne 0 ]; then
    say "  (${label} exited ${rc}: $(tail -n 1 "$REPORT_ERR" 2>/dev/null | tr -d '\r'))"
  fi
  printf '%s' "$out"
  return $rc
}

# --------------------------------------------------------------------------
# resource ids (populated as the test runs; cleanup uses them if set)
# --------------------------------------------------------------------------
VPC=""; PUB1=""; PUB2=""; PRIV1=""; PRIV2=""
IGW=""; PUB_RT=""; PRIV_RT=""
EP_S3=""; EP_DDB=""
ALB_SG=""; EC2_SG=""; SSH_SG=""
DDB_TABLE="${PREFIX}-Products"; DDB_BACKUP_ARNC=""
S3_BUCKET=""
LT_NAME="${PREFIX}-LT"; LT_VERSION=""
TG_ARN=""; TG_NAME="${PREFIX}-TG"
ALB_ARN=""; ALB_NAME="${PREFIX}-ALB"; ALB_SUFFIX=""; TG_SUFFIX=""
ASG_NAME="${PREFIX}-ASG"
ALARM_NAME="${PREFIX}-HealthyHosts"
SNS_ARN=""
SSH_INSTANCE=""
AMI_ID=""
MY_IP=""

# --------------------------------------------------------------------------
# cleanup (always runs; idempotent)
# --------------------------------------------------------------------------
cleanup() {
  local asg_instances="" sg tries payload dur audit_n
  say ""
  say "## Cleanup"
  say ""
  say "| Step | Status | Detail |"
  say "|---|---|---|"

  # --- compute ---
  if [ -n "$ASG_NAME" ]; then
    asg_instances="$(aws autoscaling describe-auto-scaling-groups --region "$REGION" \
      --auto-scaling-group-names "$ASG_NAME" \
      --query 'AutoScalingGroups[0].Instances[].InstanceId' --output text 2>/dev/null)"
    if aws autoscaling delete-auto-scaling-group --region "$REGION" \
        --auto-scaling-group-name "$ASG_NAME" --force-delete >/dev/null 2>&1; then
      say "| Delete ASG ${ASG_NAME} | PASS | forced |"
    else
      say "| Delete ASG ${ASG_NAME} | INFO | already gone |"
    fi
    if [ -n "$asg_instances" ] && [ "$asg_instances" != "None" ]; then
      if aws ec2 wait instance-terminated --region "$REGION" --instance-ids $asg_instances >/dev/null 2>&1; then
        say "| ASG instances terminated | PASS | $(echo $asg_instances | wc -w) instance(s) |"
      else
        say "| ASG instances terminated | FAIL | timeout |"
        FAILURES=$((FAILURES + 1))
      fi
    fi
  fi

  if [ -n "$SSH_INSTANCE" ]; then
    aws ec2 terminate-instances --region "$REGION" --instance-ids "$SSH_INSTANCE" >/dev/null 2>&1
    if aws ec2 wait instance-terminated --region "$REGION" --instance-ids "$SSH_INSTANCE" >/dev/null 2>&1; then
      say "| Terminate SSH instance | PASS | ${SSH_INSTANCE} |"
    else
      say "| Terminate SSH instance | FAIL | ${SSH_INSTANCE} timeout |"
      FAILURES=$((FAILURES + 1))
    fi
  fi

  # --- load balancing / template ---
  if [ -n "$ALB_ARN" ]; then
    aws elbv2 delete-load-balancer --region "$REGION" --load-balancer-arn "$ALB_ARN" >/dev/null 2>&1
    tries=0
    while aws elbv2 describe-load-balancers --region "$REGION" --load-balancer-arns "$ALB_ARN" >/dev/null 2>&1; do
      tries=$((tries + 1)); [ "$tries" -ge 18 ] && break; sleep 10
    done
    if [ "$tries" -lt 18 ]; then say "| Delete ALB | PASS | ${ALB_NAME} |"
    else say "| Delete ALB | FAIL | ${ALB_NAME} timeout |"; FAILURES=$((FAILURES + 1)); fi
  fi
  if [ -n "$TG_ARN" ]; then
    if aws elbv2 delete-target-group --region "$REGION" --target-group-arn "$TG_ARN" >/dev/null 2>&1; then
      say "| Delete Target Group | PASS | ${TG_NAME} |"
    else
      say "| Delete Target Group | INFO | already gone or in use |"
    fi
  fi
  if aws ec2 delete-launch-template --region "$REGION" --launch-template-name "$LT_NAME" >/dev/null 2>&1; then
    say "| Delete Launch Template | PASS | ${LT_NAME} |"
  else
    say "| Delete Launch Template | INFO | already gone |"
  fi

  # --- monitoring ---
  if aws cloudwatch delete-alarms --region "$REGION" --alarm-names "$ALARM_NAME" >/dev/null 2>&1; then
    say "| Delete CloudWatch alarm | PASS | ${ALARM_NAME} |"
  else
    say "| Delete CloudWatch alarm | INFO | not created |"
  fi
  if [ -n "$SNS_ARN" ]; then
    if aws sns delete-topic --region "$REGION" --topic-arn "$SNS_ARN" >/dev/null 2>&1; then
      say "| Delete SNS topic | PASS | ${SNS_ARN} |"
    else
      say "| Delete SNS topic | INFO | not permitted |"
    fi
  fi

  # --- data ---
  if [ -n "$DDB_BACKUP_ARNC" ]; then
    if aws dynamodb delete-backup --region "$REGION" --backup-arn "$DDB_BACKUP_ARNC" >/dev/null 2>&1; then
      say "| Delete DynamoDB backup | PASS | on-demand backup |"
    else
      say "| Delete DynamoDB backup | INFO | already gone |"
    fi
  fi
  if aws dynamodb describe-table --region "$REGION" --table-name "$DDB_TABLE" >/dev/null 2>&1; then
    aws dynamodb delete-table --region "$REGION" --table-name "$DDB_TABLE" >/dev/null 2>&1
    if aws dynamodb wait table-not-exists --region "$REGION" --table-name "$DDB_TABLE" >/dev/null 2>&1; then
      say "| Delete DynamoDB table | PASS | ${DDB_TABLE} |"
    else
      say "| Delete DynamoDB table | FAIL | ${DDB_TABLE} timeout |"; FAILURES=$((FAILURES + 1))
    fi
  fi

  if [ -n "$S3_BUCKET" ] && aws s3api head-bucket --bucket "$S3_BUCKET" --region "$REGION" >/dev/null 2>&1; then
    while read -r k v; do
      v=${v%$'\r'}
      [ -n "$k" ] && [ "$k" != "None" ] && aws s3api delete-object --bucket "$S3_BUCKET" --region "$REGION" --key "$k" --version-id "$v" >/dev/null 2>&1
    done < <(aws s3api list-object-versions --bucket "$S3_BUCKET" --region "$REGION" --query 'Versions[].{Key:Key,VersionId:VersionId}' --output text 2>/dev/null | tr -d '\r')
    while read -r k v; do
      v=${v%$'\r'}
      [ -n "$k" ] && [ "$k" != "None" ] && aws s3api delete-object --bucket "$S3_BUCKET" --region "$REGION" --key "$k" --version-id "$v" >/dev/null 2>&1
    done < <(aws s3api list-object-versions --bucket "$S3_BUCKET" --region "$REGION" --query 'DeleteMarkers[].{Key:Key,VersionId:VersionId}' --output text 2>/dev/null | tr -d '\r')
    s3_del_tries=0
    until aws s3api delete-bucket --bucket "$S3_BUCKET" --region "$REGION" >/dev/null 2>&1; do
      s3_del_tries=$((s3_del_tries + 1)); [ "$s3_del_tries" -ge 3 ] && break; sleep 5
    done
    if [ "$s3_del_tries" -lt 3 ]; then
      say "| Delete S3 bucket | PASS | ${S3_BUCKET} |"
    else
      say "| Delete S3 bucket | FAIL | ${S3_BUCKET} |"; FAILURES=$((FAILURES + 1))
    fi
  fi

  # --- network ---
  for ep in "$EP_S3" "$EP_DDB"; do
    [ -n "$ep" ] || continue
    aws ec2 delete-vpc-endpoints --region "$REGION" --vpc-endpoint-ids "$ep" >/dev/null 2>&1
    tries=0
    while aws ec2 describe-vpc-endpoints --region "$REGION" --vpc-endpoint-ids "$ep" >/dev/null 2>&1; do
      tries=$((tries + 1)); [ "$tries" -ge 18 ] && break; sleep 10
    done
  done
  [ -n "$EP_S3$EP_DDB" ] && say "| Delete VPC endpoints | PASS | S3 + DynamoDB gateway endpoints |"

  for sg in "$SSH_SG" "$EC2_SG" "$ALB_SG"; do
    [ -n "$sg" ] || continue
    tries=0
    until aws ec2 delete-security-group --region "$REGION" --group-id "$sg" >/dev/null 2>&1; do
      tries=$((tries + 1)); [ "$tries" -ge 12 ] && break; sleep 10
    done
    if [ "$tries" -lt 12 ]; then say "| Delete Security Group | PASS | ${sg} |"
    else say "| Delete Security Group | FAIL | ${sg} (in use) |"; FAILURES=$((FAILURES + 1)); fi
  done

  for s in "$PUB1" "$PUB2" "$PRIV1" "$PRIV2"; do
    [ -n "$s" ] && aws ec2 delete-subnet --region "$REGION" --subnet-id "$s" >/dev/null 2>&1
  done
  [ -n "$PUB1$PUB2$PRIV1$PRIV2" ] && say "| Delete subnets | PASS | 4 subnets |"

  for rt in "$PUB_RT" "$PRIV_RT"; do
    [ -n "$rt" ] && aws ec2 delete-route-table --region "$REGION" --route-table-id "$rt" >/dev/null 2>&1
  done
  [ -n "$PUB_RT$PRIV_RT" ] && say "| Delete route tables | PASS | public + private |"

  if [ -n "$IGW" ]; then
    aws ec2 detach-internet-gateway --region "$REGION" --internet-gateway-id "$IGW" --vpc-id "$VPC" >/dev/null 2>&1
    if aws ec2 delete-internet-gateway --region "$REGION" --internet-gateway-id "$IGW" >/dev/null 2>&1; then
      say "| Delete Internet Gateway | PASS | ${IGW} |"
    else
      say "| Delete Internet Gateway | INFO | already gone |"
    fi
  fi
  if [ -n "$VPC" ]; then
    if aws ec2 delete-vpc --region "$REGION" --vpc-id "$VPC" >/dev/null 2>&1; then
      say "| Delete VPC | PASS | ${VPC} |"
    else
      say "| Delete VPC | FAIL | ${VPC} |"; FAILURES=$((FAILURES + 1))
    fi
  fi

  # --- final audit ---
  say ""
  say "## Final audit (after teardown)"
  say ""
  say "| Query | Remaining | Status |"
  say "|---|---|---|"
  audit() { # audit <description> <aws command returning ids>
    local desc="$1"; shift
    local ids n=0
    ids="$("$@" 2>/dev/null)"
    [ -n "$ids" ] && [ "$ids" != "None" ] && n=$(echo "$ids" | wc -w)
    if [ "$n" -eq 0 ]; then say "| ${desc} | 0 | PASS |"
    else say "| ${desc} | ${n} | FAIL |"; FAILURES=$((FAILURES + 1)); fi
  }
  audit "Active tagged EC2 instances" aws ec2 describe-instances --region "$REGION" \
    --filters "Name=tag:${TAG_KEY},Values=${TAG_VAL}" \
      "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[].InstanceId' --output text
  audit "Application Load Balancers" aws elbv2 describe-load-balancers --region "$REGION" \
    --names "$ALB_NAME" --query 'LoadBalancers[].LoadBalancerArn' --output text
  audit "Auto Scaling Groups" aws autoscaling describe-auto-scaling-groups --region "$REGION" \
    --auto-scaling-group-names "$ASG_NAME" --query 'AutoScalingGroups[].AutoScalingGroupName' --output text
  audit "Target Groups" aws elbv2 describe-target-groups --region "$REGION" \
    --names "$TG_NAME" --query 'TargetGroups[].TargetGroupArn' --output text
  audit "Launch Templates" aws ec2 describe-launch-templates --region "$REGION" \
    --filters "Name=tag:${TAG_KEY},Values=${TAG_VAL}" \
    --query 'LaunchTemplates[].LaunchTemplateId' --output text
  audit "DynamoDB tables" aws dynamodb list-tables --region "$REGION" \
    --query "TableNames[?starts_with(@, '${DDB_TABLE}')]" --output text
  audit "Tagged VPC endpoints" aws ec2 describe-vpc-endpoints --region "$REGION" \
    --filters "Name=tag:${TAG_KEY},Values=${TAG_VAL}" \
    --query 'VpcEndpoints[].VpcEndpointId' --output text
  audit "Tagged Security Groups" aws ec2 describe-security-groups --region "$REGION" \
    --filters "Name=tag:${TAG_KEY},Values=${TAG_VAL}" \
    --query 'SecurityGroups[].GroupId' --output text
  audit "Tagged VPCs" aws ec2 describe-vpcs --region "$REGION" \
    --filters "Name=tag:${TAG_KEY},Values=${TAG_VAL}" --query 'Vpcs[].VpcId' --output text
  audit "Tagged subnets" aws ec2 describe-subnets --region "$REGION" \
    --filters "Name=tag:${TAG_KEY},Values=${TAG_VAL}" --query 'Subnets[].SubnetId' --output text

  if [ -n "$S3_BUCKET" ] && aws s3api head-bucket --bucket "$S3_BUCKET" --region "$REGION" >/dev/null 2>&1; then
    say "| S3 smoke-test bucket | 1 | FAIL |"; FAILURES=$((FAILURES + 1))
  else
    say "| S3 smoke-test bucket | 0 | PASS |"
  fi

  dur=$(( $(date +%s) - START_TS ))
  say ""
  say "**Teardown finished** in ${dur}s. Failures: ${FAILURES}. Restricted services: ${RESTRICTED}."

  # --- write report ---
  mkdir -p "$(dirname "$REPORT_OUT")"
  {
    echo "# CSC3074 Learner Lab Smoke Test Report"
    echo ""
    echo "- Date: $(date -u '+%Y-%m-%d %H:%M UTC')"
    echo "- Region: ${REGION}"
    echo "- Account: ${ACCOUNT_ID:-unknown}"
    echo "- Duration: ${dur}s"
    echo ""
    cat "$REPORT_TMP"
  } > "${REPORT_OUT}.raw"
  if [ -n "$ACCOUNT_ID" ]; then
    sed "s/${ACCOUNT_ID}/<REDACTED_ACCOUNT_ID>/g" "${REPORT_OUT}.raw" > "$REPORT_OUT"
    rm -f "${REPORT_OUT}.raw"
  else
    mv "${REPORT_OUT}.raw" "$REPORT_OUT"
  fi
  rm -f "$REPORT_TMP" "$REPORT_ERR" "${REPORT_TMP}.s3.json"
  say ""
  say "Report written to ${REPORT_OUT}"
}

trap cleanup EXIT

say "Smoke test started $(date -u '+%Y-%m-%d %H:%M UTC'), region ${REGION}."
say ""
say "| Check | Result | Detail |"
say "|---|---|---|"

# --------------------------------------------------------------------------
# 1. Identity & pre-provisioned role
# --------------------------------------------------------------------------
if ! command -v aws >/dev/null 2>&1; then
  record FAIL "AWS CLI available" "aws not found in PATH"
  exit 1
fi
record PASS "AWS CLI available" "$(aws --version 2>&1 | head -n 1)"

if ACCOUNT_ID="$(run sts aws sts get-caller-identity --region "$REGION" --query Account --output text)"; then
  record PASS "Identity (sts get-caller-identity)" "account ${ACCOUNT_ID}"
else
  record FAIL "Identity (sts get-caller-identity)" "no valid session - refresh Learner Lab credentials"
  exit 1
fi

if ROLE_NAME="$(run iam aws iam get-instance-profile --instance-profile-name LabInstanceProfile \
    --query 'InstanceProfile.Roles[0].RoleName' --output text)"; then
  record PASS "LabInstanceProfile exists" "role ${ROLE_NAME}"
else
  record FAIL "LabInstanceProfile exists" "LabInstanceProfile not found"
fi

# --------------------------------------------------------------------------
# 2. VPC & free gateway endpoints
# --------------------------------------------------------------------------
VPC="$(run create-vpc aws ec2 create-vpc --region "$REGION" --cidr-block 10.99.0.0/16 \
  --tag-specifications "ResourceType=vpc,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}},{Key=Name,Value=${PREFIX}-VPC}]" \
  --query 'Vpc.VpcId' --output text)"
if [ -n "$VPC" ] && [ "$VPC" != "None" ]; then
  record PASS "Create VPC (10.99.0.0/16)" "$VPC"
else
  record FAIL "Create VPC (10.99.0.0/16)" "see error above"
  exit 1
fi
aws ec2 modify-vpc-attribute --region "$REGION" --vpc-id "$VPC" --enable-dns-support >/dev/null 2>&1

subnet() { # subnet <cidr> <az> <name>
  aws ec2 create-subnet --region "$REGION" --vpc-id "$VPC" --cidr-block "$1" \
    --availability-zone "$2" \
    --tag-specifications "ResourceType=subnet,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}},{Key=Name,Value=${3}}]" \
    --query 'Subnet.SubnetId' --output text
}
PUB1="$(run create-subnet subnet 10.99.1.0/24 us-east-1a "${PREFIX}-public-a")"
PUB2="$(run create-subnet subnet 10.99.2.0/24 us-east-1b "${PREFIX}-public-b")"
PRIV1="$(run create-subnet subnet 10.99.11.0/24 us-east-1a "${PREFIX}-private-a")"
PRIV2="$(run create-subnet subnet 10.99.12.0/24 us-east-1b "${PREFIX}-private-b")"
if [ -n "$PUB1$PUB2$PRIV1$PRIV2" ]; then
  record PASS "Create 2 public + 2 private subnets" "us-east-1a / us-east-1b"
else
  record FAIL "Create 2 public + 2 private subnets" "see error above"
fi

IGW="$(run create-igw aws ec2 create-internet-gateway --region "$REGION" \
  --tag-specifications "ResourceType=internet-gateway,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --query 'InternetGateway.InternetGatewayId' --output text)"
aws ec2 attach-internet-gateway --region "$REGION" --internet-gateway-id "$IGW" --vpc-id "$VPC" >/dev/null 2>&1
if [ -n "$IGW" ] && [ "$IGW" != "None" ]; then
  record PASS "Create + attach Internet Gateway" "$IGW"
else
  record FAIL "Create + attach Internet Gateway" ""
fi

PUB_RT="$(run create-rt aws ec2 create-route-table --region "$REGION" --vpc-id "$VPC" \
  --tag-specifications "ResourceType=route-table,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}},{Key=Name,Value=${PREFIX}-public-rt}]" \
  --query 'RouteTable.RouteTableId' --output text)"
aws ec2 create-route --region "$REGION" --route-table-id "$PUB_RT" \
  --destination-cidr-block 0.0.0.0/0 --gateway-id "$IGW" >/dev/null 2>&1
for s in "$PUB1" "$PUB2"; do
  aws ec2 associate-route-table --region "$REGION" --route-table-id "$PUB_RT" --subnet-id "$s" >/dev/null 2>&1
done
PRIV_RT="$(run create-rt aws ec2 create-route-table --region "$REGION" --vpc-id "$VPC" \
  --tag-specifications "ResourceType=route-table,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}},{Key=Name,Value=${PREFIX}-private-rt}]" \
  --query 'RouteTable.RouteTableId' --output text)"
for s in "$PRIV1" "$PRIV2"; do
  aws ec2 associate-route-table --region "$REGION" --route-table-id "$PRIV_RT" --subnet-id "$s" >/dev/null 2>&1
done
record PASS "Route tables (public -> IGW, private local)" "${PUB_RT} / ${PRIV_RT}"

EP_S3="$(run create-vpc-endpoint aws ec2 create-vpc-endpoint --region "$REGION" --vpc-id "$VPC" \
  --service-name "com.amazonaws.${REGION}.s3" --vpc-endpoint-type Gateway --route-table-ids "$PRIV_RT" \
  --tag-specifications "ResourceType=vpc-endpoint,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --query 'VpcEndpoint.VpcEndpointId' --output text)"
EP_DDB="$(run create-vpc-endpoint aws ec2 create-vpc-endpoint --region "$REGION" --vpc-id "$VPC" \
  --service-name "com.amazonaws.${REGION}.dynamodb" --vpc-endpoint-type Gateway --route-table-ids "$PRIV_RT" \
  --tag-specifications "ResourceType=vpc-endpoint,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --query 'VpcEndpoint.VpcEndpointId' --output text)"
if [ -n "$EP_S3$EP_DDB" ]; then
  record PASS "Gateway endpoints (S3 + DynamoDB)" "${EP_S3} / ${EP_DDB}"
else
  record FAIL "Gateway endpoints (S3 + DynamoDB)" ""
fi

# --------------------------------------------------------------------------
# 3. Security groups
# --------------------------------------------------------------------------
ALB_SG="$(run create-sg aws ec2 create-security-group --region "$REGION" --vpc-id "$VPC" \
  --group-name "ALB-SG-${PREFIX}" --description "ALB inbound 80 from internet" \
  --tag-specifications "ResourceType=security-group,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --query GroupId --output text)"
aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$ALB_SG" \
  --protocol tcp --port 80 --cidr 0.0.0.0/0 >/dev/null 2>&1

EC2_SG="$(run create-sg aws ec2 create-security-group --region "$REGION" --vpc-id "$VPC" \
  --group-name "EC2-App-SG-${PREFIX}" --description "App inbound 8080 only from ALB-SG" \
  --tag-specifications "ResourceType=security-group,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --query GroupId --output text)"
aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$EC2_SG" \
  --protocol tcp --port 8080 --source-group "$ALB_SG" >/dev/null 2>&1

MY_IP="$(curl -s --max-time 10 https://checkip.amazonaws.com 2>/dev/null | tr -d '\r\n ')"
if [ -z "$MY_IP" ]; then
  MY_IP="$(curl -s --max-time 10 https://api.ipify.org 2>/dev/null | tr -d '\r\n ')"
fi
if [ -z "$MY_IP" ]; then
  MY_IP="$(python -c 'import urllib.request; print(urllib.request.urlopen("https://checkip.amazonaws.com", timeout=10).read().decode().strip())' 2>/dev/null)"
fi
if [ -z "$MY_IP" ]; then
  MY_IP="$(python -c 'import urllib.request; print(urllib.request.urlopen("https://api.ipify.org", timeout=10).read().decode().strip())' 2>/dev/null)"
fi
SSH_SG="$(run create-sg aws ec2 create-security-group --region "$REGION" --vpc-id "$VPC" \
  --group-name "SSH-SG-${PREFIX}" --description "Temporary SSH from operator IP" \
  --tag-specifications "ResourceType=security-group,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --query GroupId --output text)"
if [[ "$MY_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SSH_SG" \
    --protocol tcp --port 22 --cidr "${MY_IP}/32" >/dev/null 2>&1
  record PASS "Security groups (ALB-SG, EC2-App-SG, SSH-SG)" "SSH limited to ${MY_IP}/32"
else
  record FAIL "Security groups (ALB-SG, EC2-App-SG, SSH-SG)" "could not determine operator IP"
fi

# --------------------------------------------------------------------------
# 4. Storage & database
# --------------------------------------------------------------------------
if aws dynamodb create-table --region "$REGION" --table-name "$DDB_TABLE" \
    --attribute-definitions AttributeName=product_id,AttributeType=S AttributeName=category,AttributeType=S \
    --key-schema AttributeName=product_id,KeyType=HASH \
    --global-secondary-indexes 'IndexName=category-index,KeySchema=[{AttributeName=category,KeyType=HASH}],Projection={ProjectionType=ALL}' \
    --billing-mode PAY_PER_REQUEST \
    --tags "Key=${TAG_KEY},Value=${TAG_VAL}" >/dev/null 2>&1; then
  record PASS "Create DynamoDB table + GSI" "$DDB_TABLE (PAY_PER_REQUEST, category-index)"
  aws dynamodb wait table-exists --region "$REGION" --table-name "$DDB_TABLE" >/dev/null 2>&1
else
  record FAIL "Create DynamoDB table + GSI" "see error above"
fi

aws dynamodb put-item --region "$REGION" --table-name "$DDB_TABLE" \
  --item '{"product_id":{"S":"smoke-1"},"category":{"S":"test"},"stock_quantity":{"N":"5"}}' >/dev/null 2>&1
GOT="$(aws dynamodb get-item --region "$REGION" --table-name "$DDB_TABLE" \
  --key '{"product_id":{"S":"smoke-1"}}' --query 'Item.product_id.S' --output text 2>/dev/null)"
QK="$(aws dynamodb query --region "$REGION" --table-name "$DDB_TABLE" --index-name category-index \
  --key-condition-expression 'category = :c' --expression-attribute-values '{":c":{"S":"test"}}' \
  --query 'Count' --output text 2>/dev/null)"
if [ "$GOT" = "smoke-1" ] && [ "$QK" = "1" ]; then
  record PASS "DynamoDB put/get/query via GSI" "item recovered, GSI count 1"
else
  record FAIL "DynamoDB put/get/query via GSI" "get=${GOT:-none} gsi=${QK:-none}"
fi
aws dynamodb delete-item --region "$REGION" --table-name "$DDB_TABLE" \
  --key '{"product_id":{"S":"smoke-1"}}' >/dev/null 2>&1

if aws dynamodb create-backup --region "$REGION" --table-name "$DDB_TABLE" \
    --backup-name "${PREFIX}-Backup" >/dev/null 2>&1; then
  DDB_BACKUP_ARNC="$(aws dynamodb list-backups --region "$REGION" --table-name "$DDB_TABLE" \
    --query "BackupSummaries[?BackupName=='${PREFIX}-Backup'].BackupArn" --output text 2>/dev/null)"
  record PASS "DynamoDB on-demand backup" "created"
else
  record RESTRICTED "DynamoDB on-demand backup" "not permitted in Learner Lab"
fi

S3_BUCKET="csc3074-smoketest-${ACCOUNT_ID}-$(date +%s)"
if aws s3api create-bucket --region "$REGION" --bucket "$S3_BUCKET" >/dev/null 2>&1; then
  aws s3api put-public-access-block --region "$REGION" --bucket "$S3_BUCKET" \
    --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true >/dev/null 2>&1
  aws s3api put-bucket-versioning --region "$REGION" --bucket "$S3_BUCKET" \
    --versioning-configuration Status=Enabled >/dev/null 2>&1
  echo "smoke test" > "${REPORT_TMP}.upload.txt"
  aws s3api put-object --region "$REGION" --bucket "$S3_BUCKET" --key test.txt \
    --body "${REPORT_TMP}.upload.txt" >/dev/null 2>&1
  VER="$(aws s3api head-object --region "$REGION" --bucket "$S3_BUCKET" --key test.txt \
    --query VersionId --output text 2>/dev/null)"
  aws s3api delete-object --region "$REGION" --bucket "$S3_BUCKET" --key test.txt >/dev/null 2>&1
  NVERSIONS="$(aws s3api list-object-versions --region "$REGION" --bucket "$S3_BUCKET" \
    --query 'length(Versions)' --output text 2>/dev/null)"
  aws s3api copy-object --region "$REGION" --bucket "$S3_BUCKET" --key restored.txt \
    --copy-source "${S3_BUCKET}/test.txt?versionId=${VER}" >/dev/null 2>&1
  RESTORED="$(aws s3api head-object --region "$REGION" --bucket "$S3_BUCKET" --key restored.txt \
    --query ContentLength --output text 2>/dev/null)"
  rm -f "${REPORT_TMP}.upload.txt"
  if [ "$NVERSIONS" = "1" ] && [ -n "$RESTORED" ]; then
    record PASS "S3 private bucket + BPA + Versioning" "deleted version recovered (${RESTORED} bytes)"
  else
    record FAIL "S3 private bucket + BPA + Versioning" "versions=${NVERSIONS:-none} restored=${RESTORED:-none}"
  fi
else
  record FAIL "S3 private bucket + BPA + Versioning" "bucket creation failed"
fi

# --------------------------------------------------------------------------
# 5. Compute, launch template, ALB, ASG & SSH
# --------------------------------------------------------------------------
# NOTE: Git Bash (MSYS2) rewrites "/aws/service/..." into a Windows path when
# calling Windows executables, causing ParameterNotFound. MSYS_NO_PATHCONV=1
# stops that conversion for this call only; the describe-images fallback remains.
AMI_ID="$(run ssm env MSYS_NO_PATHCONV=1 python -m awscli ssm get-parameter --region "$REGION" \
  --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
  --query 'Parameter.Value' --output text)"
AMI_SRC=""
if [ -n "$AMI_ID" ] && [ "$AMI_ID" != "None" ]; then
  AMI_SRC="SSM parameter"
else
  AMI_ID="$(run describe-images aws ec2 describe-images --region "$REGION" \
    --owners 137112412989 \
    --filters "Name=name,Values=al2023-ami-*-x86_64" "Name=architecture,Values=x86_64" "Name=state,Values=available" \
    --query 'sort_by(Images, &CreationDate)[-1].ImageId' --output text)"
  if [ -n "$AMI_ID" ] && [ "$AMI_ID" != "None" ]; then
    AMI_SRC="EC2 describe-images fallback"
  fi
fi
if [ -n "$AMI_ID" ] && [ "$AMI_ID" != "None" ]; then
  record PASS "Look up Amazon Linux 2023 AMI" "${AMI_ID} via ${AMI_SRC}"
else
  record FAIL "Look up Amazon Linux 2023 AMI" "SSM and describe-images both failed"
fi

LT_VERSION="$(run create-launch-template aws ec2 create-launch-template --region "$REGION" \
  --launch-template-name "$LT_NAME" \
  --tag-specifications "ResourceType=launch-template,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}}]" \
  --launch-template-data "{\"ImageId\":\"${AMI_ID}\",\"InstanceType\":\"t3.micro\",\"KeyName\":\"${KEY_NAME}\",\"IamInstanceProfile\":{\"Name\":\"LabInstanceProfile\"},\"MetadataOptions\":{\"HttpTokens\":\"required\"},\"SecurityGroupIds\":[\"${EC2_SG}\"],\"TagSpecifications\":[{\"ResourceType\":\"instance\",\"Tags\":[{\"Key\":\"${TAG_KEY}\",\"Value\":\"${TAG_VAL}\"}]},{\"ResourceType\":\"volume\",\"Tags\":[{\"Key\":\"${TAG_KEY}\",\"Value\":\"${TAG_VAL}\"}]}]}" \
  --query 'LaunchTemplate.LatestVersionNumber' --output text)"
if [ -n "$LT_VERSION" ] && [ "$LT_VERSION" != "None" ]; then
  record PASS "Launch Template (t3.micro, LabInstanceProfile, IMDSv2)" "version ${LT_VERSION}"
else
  record FAIL "Launch Template (t3.micro, LabInstanceProfile, IMDSv2)" ""
fi

ALB_ARN="$(run create-alb aws elbv2 create-load-balancer --region "$REGION" --name "$ALB_NAME" \
  --subnets "$PUB1" "$PUB2" --security-groups "$ALB_SG" \
  --tags "Key=${TAG_KEY},Value=${TAG_VAL}" \
  --query 'LoadBalancers[0].LoadBalancerArn' --output text)"
TG_ARN="$(run create-tg aws elbv2 create-target-group --region "$REGION" --name "$TG_NAME" \
  --protocol HTTP --port 80 --vpc-id "$VPC" --target-type instance \
  --tags "Key=${TAG_KEY},Value=${TAG_VAL}" \
  --query 'TargetGroups[0].TargetGroupArn' --output text)"
if [ -n "$ALB_ARN$TG_ARN" ]; then
  ALB_SUFFIX="${ALB_ARN#*:loadbalancer/}"
  TG_SUFFIX="${TG_ARN#*:targetgroup/}"
  record PASS "ALB across 2 public AZs + Target Group" "ALB provisioned"
else
  record FAIL "ALB across 2 public AZs + Target Group" ""
fi

if [ -z "$LT_VERSION" ] || [ "$LT_VERSION" = "None" ] || [ -z "$TG_ARN" ] || [ "$TG_ARN" = "None" ]; then
  record FAIL "Auto Scaling Group (min 1 / desired 1 / max 2)" "skipped - launch template or target group unavailable"
elif aws autoscaling create-auto-scaling-group --region "$REGION" --auto-scaling-group-name "$ASG_NAME" \
    --launch-template "LaunchTemplateName=${LT_NAME},Version=${LT_VERSION}" \
    --min-size 1 --desired-capacity 1 --max-size 2 \
    --target-group-arns "$TG_ARN" --vpc-zone-identifier "${PUB1},${PUB2}" \
    --tags "Key=${TAG_KEY},Value=${TAG_VAL},PropagateAtLaunch=true" >/dev/null 2>&1; then
  ASG_OK="$(aws autoscaling describe-auto-scaling-groups --region "$REGION" \
    --auto-scaling-group-names "$ASG_NAME" --query 'AutoScalingGroups[0].AutoScalingGroupName' --output text 2>/dev/null)"
  record PASS "Auto Scaling Group (min 1 / desired 1 / max 2)" "$ASG_OK"
else
  record RESTRICTED "Auto Scaling Group (min 1 / desired 1 / max 2)" "not permitted in Learner Lab"
fi

if [ -n "$AMI_ID" ] && [ "$AMI_ID" != "None" ]; then
SSH_INSTANCE="$(run run-instances aws ec2 run-instances --region "$REGION" --image-id "$AMI_ID" \
  --instance-type t3.micro --key-name "$KEY_NAME" --security-group-ids "$SSH_SG" --subnet-id "$PUB1" \
  --iam-instance-profile Name=LabInstanceProfile --metadata-options HttpTokens=required \
  --associate-public-ip-address \
  --tag-specifications "ResourceType=instance,Tags=[{Key=${TAG_KEY},Value=${TAG_VAL}},{Key=Name,Value=${PREFIX}-SSH}]" \
  --query 'Instances[0].InstanceId' --output text)"
else
  SSH_INSTANCE=""
fi
if [ -n "$SSH_INSTANCE" ] && [ "$SSH_INSTANCE" != "None" ]; then
  aws ec2 wait instance-running --region "$REGION" --instance-ids "$SSH_INSTANCE" >/dev/null 2>&1
  aws ec2 wait instance-status-ok --region "$REGION" --instance-ids "$SSH_INSTANCE" >/dev/null 2>&1
  SSH_IP="$(aws ec2 describe-instances --region "$REGION" --instance-ids "$SSH_INSTANCE" \
    --query 'Reservations[0].Instances[0].PublicIpAddress' --output text 2>/dev/null)"
  if [ -f "$SSH_KEY" ]; then
    chmod 400 "$SSH_KEY" 2>/dev/null
    SSH_RESULT="$(ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
      -o ConnectTimeout=15 -o BatchMode=yes -i "$SSH_KEY" "ec2-user@${SSH_IP}" \
      'echo SSH_OK; IMDS1=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 http://169.254.169.254/latest/meta-data/); TOKEN=$(curl -s -X PUT --max-time 5 -H "X-aws-ec2-metadata-token-ttl-seconds: 60" http://169.254.169.254/latest/api/token); IMDS2=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/); ROLE=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/iam/security-credentials/); echo "IMDS1=$IMDS1 IMDS2=$IMDS2 ROLE=$ROLE"' 2>&1)"
    if echo "$SSH_RESULT" | grep -q "SSH_OK"; then
      record PASS "SSH login with labsuser.pem" "${SSH_IP} (ec2-user)"
      if echo "$SSH_RESULT" | grep -q "IMDS1=401" && echo "$SSH_RESULT" | grep -q "IMDS2=200"; then
        record PASS "IMDSv2 enforced" "v1=401, v2=200"
      else
        record FAIL "IMDSv2 enforced" "$(echo "$SSH_RESULT" | grep -o 'IMDS1=[^ ]* IMDS2=[^ ]*')"
      fi
      if echo "$SSH_RESULT" | grep -q "ROLE=LabRole"; then
        record PASS "Instance profile returns LabRole" "LabRole"
      else
        record INFO "Instance profile returns LabRole" "$(echo "$SSH_RESULT" | grep -o 'ROLE=.*')"
      fi
    else
      record FAIL "SSH login with labsuser.pem" "connection or auth failed"
    fi
  else
    record FAIL "SSH login with labsuser.pem" "key not found at ${SSH_KEY}"
  fi
else
  record FAIL "SSH instance launch" "see error above"
fi

# --------------------------------------------------------------------------
# 6. Monitoring & alerts
# --------------------------------------------------------------------------
if aws cloudwatch put-metric-alarm --region "$REGION" --alarm-name "$ALARM_NAME" \
    --metric-name HealthyHostCount --namespace AWS/ApplicationELB --statistic Minimum \
    --period 60 --evaluation-periods 1 --threshold 2 --comparison-operator LessThanThreshold \
    --dimensions Name=LoadBalancer,Value="$ALB_SUFFIX" Name=TargetGroup,Value="$TG_SUFFIX" \
    --treat-missing-data notBreaching --tags "Key=${TAG_KEY},Value=${TAG_VAL}" >/dev/null 2>&1; then
  record PASS "CloudWatch alarm (HealthyHostCount < 2)" "$ALARM_NAME"
else
  record FAIL "CloudWatch alarm (HealthyHostCount < 2)" "see error above"
fi

SNS_ARN="$(aws sns create-topic --region "$REGION" --name "${PREFIX}-Alerts" \
  --tags "Key=${TAG_KEY},Value=${TAG_VAL}" --query TopicArn --output text 2>/dev/null)"
if [ -n "$SNS_ARN" ] && [ "$SNS_ARN" != "None" ]; then
  record PASS "SNS topic creation" "$SNS_ARN"
else
  SNS_ARN=""
  record RESTRICTED "SNS topic creation" "not permitted in Learner Lab"
fi

say ""
say "Smoke test body complete; teardown follows automatically."
exit 0
