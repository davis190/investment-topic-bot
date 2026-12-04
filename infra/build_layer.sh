#!/usr/bin/env bash
# Build the arm64 / Python 3.13 deps layer from prebuilt wheels so it works on any build host.
# boto3 comes with the Lambda runtime and is NOT bundled here.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=.build/layer/python
rm -rf .build/layer && mkdir -p "$OUT"
"${PYTHON:-python3}" -m pip install --quiet --no-compile \
  --platform manylinux2014_aarch64 --implementation cp --python-version 3.13 --only-binary=:all: \
  --target "$OUT" -r infra/requirements-layer.txt
echo "layer built: $(du -sh .build/layer | cut -f1)"
