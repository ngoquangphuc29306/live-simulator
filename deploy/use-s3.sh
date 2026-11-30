#!/bin/sh
# Switches image uploads to a private S3 bucket, after checking the server's IAM role can write and read it.
# Run:  sh ~/apps/livehunt/deploy/use-s3.sh <bucket-name> [region]
set -eu
BUCKET=${1:?usage: use-s3.sh <bucket-name> [region]}
REGION=${2:-ap-southeast-1}
BE="$(cd "$(dirname "$0")/.." && pwd)/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"
ENV="$BE/.env"

# A container reaches the role only if the instance allows two network hops.
probe=$(docker run --rm -e AWS_REGION="$REGION" amazon/aws-cli sts get-caller-identity --query Arn --output text 2>&1) || {
  echo "The containers cannot get AWS credentials. Check the IAM role and the metadata hop limit (2)." >&2
  echo "$probe" | tail -2 >&2; exit 1; }
echo "role: $probe"
docker run --rm -e AWS_REGION="$REGION" --entrypoint sh amazon/aws-cli -c \
  "echo ok > /tmp/p && aws s3 cp /tmp/p s3://$BUCKET/probe.txt --only-show-errors && aws s3 cp s3://$BUCKET/probe.txt /tmp/q --only-show-errors"
echo "bucket $BUCKET: write and read work"

grep -v -E '^(S3_BUCKET|AWS_REGION)=' "$ENV" > "$ENV.new"
printf 'S3_BUCKET=%s\nAWS_REGION=%s\n' "$BUCKET" "$REGION" >> "$ENV.new"
chmod 600 "$ENV.new" && mv "$ENV.new" "$ENV"
cd "$BE" && docker compose up -d account-service product-service api-gateway web 2>&1 | grep -v LIVEKIT_KEYS
echo "Uploads now go to s3://$BUCKET"
