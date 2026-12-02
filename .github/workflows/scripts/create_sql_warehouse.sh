#!/bin/bash

set -e

echo "Checking SQL Warehouse..."

TOKEN_RESPONSE=$(curl -s -X POST "${DATABRICKS_HOST}/oidc/v1/token" \
-H "Content-Type: application/x-www-form-urlencoded" \
-d "grant_type=client_credentials" \
-d "scope=all-apis" \
-d "client_id=${DATABRICKS_CLIENT_ID}" \
-d "client_secret=${DATABRICKS_CLIENT_SECRET}")

ACCESS_TOKEN=$(echo "$TOKEN_RESPONSE" | jq -r '.access_token')

WAREHOUSE_NAME="edh-serverless-warehouse-${ENVIRONMENT}"

WAREHOUSES=$(curl -s \
-H "Authorization: Bearer ${ACCESS_TOKEN}" \
"${DATABRICKS_HOST}/api/2.0/sql/warehouses")

WAREHOUSE_ID=$(echo "$WAREHOUSES" | jq -r \
--arg name "$WAREHOUSE_NAME" \
'.warehouses[]? | select(.name==$name) | .id')

if [ -n "$WAREHOUSE_ID" ]; then
    echo "Warehouse already exists : $WAREHOUSE_ID"
    exit 0
fi

echo "Creating warehouse $WAREHOUSE_NAME"

curl -s -X POST \
"${DATABRICKS_HOST}/api/2.0/sql/warehouses" \
-H "Authorization: Bearer ${ACCESS_TOKEN}" \
-H "Content-Type: application/json" \
-d "{
  \"name\":\"${WAREHOUSE_NAME}\",
  \"cluster_size\":\"2X-Small\",
  \"min_num_clusters\":1,
  \"max_num_clusters\":1,
  \"auto_stop_mins\":2,
  \"enable_serverless_compute\":true,
  \"enable_photon\":true,
  \"tags\":{
    \"Environment\":\"${ENVIRONMENT}\",
    \"CreatedBy\":\"github-actions\",
    \"Project\":\"${PROJECT_NAME}\"
  }
}"
