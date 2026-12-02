#!/bin/bash

set -e

echo "Validating bundle..."

databricks bundle validate --target ${TARGET}

echo "Deploying bundle..."

databricks bundle deploy \
  --target ${TARGET} \
  --force-lock

echo "Deployment completed."
