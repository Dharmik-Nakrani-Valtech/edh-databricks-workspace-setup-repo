#!/bin/bash

set -e

TOKEN_RESPONSE=$(curl -s -X POST "${DATABRICKS_HOST}/oidc/v1/token" \
-H "Content-Type: application/x-www-form-urlencoded" \
-d "grant_type=client_credentials" \
-d "scope=all-apis" \
-d "client_id=${DATABRICKS_CLIENT_ID}" \
-d "client_secret=${DATABRICKS_CLIENT_SECRET}")

ACCESS_TOKEN=$(echo "$TOKEN_RESPONSE" | jq -r '.access_token')

JOB_ID=$(curl -s \
"${DATABRICKS_HOST}/api/2.1/jobs/list?name=${JOB_NAME}" \
-H "Authorization: Bearer ${ACCESS_TOKEN}" \
| jq -r '.jobs[0].job_id // empty')

if [ -z "$JOB_ID" ]; then
    echo "Job not found: ${JOB_NAME}"
    exit 1
fi

ACTIVE_RUN=$(curl -s \
"${DATABRICKS_HOST}/api/2.1/jobs/runs/list?job_id=${JOB_ID}&active_only=true" \
-H "Authorization: Bearer ${ACCESS_TOKEN}" \
| jq -r '.runs[0].run_id')

if [ -n "$ACTIVE_RUN" ] && [ "$ACTIVE_RUN" != "null" ]; then
    echo "Job already running: ${ACTIVE_RUN}"
    exit 0
fi

curl -s -X POST \
"${DATABRICKS_HOST}/api/2.1/jobs/run-now" \
-H "Authorization: Bearer ${ACCESS_TOKEN}" \
-H "Content-Type: application/json" \
-d "{\"job_id\":${JOB_ID}}"

echo "Job triggered successfully."
