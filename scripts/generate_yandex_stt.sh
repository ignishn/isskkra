#!/usr/bin/env sh
set -e

mkdir -p build
mkdir -p generated
if [ -d "build/cloudapi" ]; then
    rm -rf build/cloudapi
fi
git clone https://github.com/yandex-cloud/cloudapi build/cloudapi

cd build/cloudapi
mkdir output

python3 -m grpc_tools.protoc -I . -I third_party/googleapis \
  --python_out=../../generated \
  --grpc_python_out=../../generated \
    google/api/http.proto \
    google/api/annotations.proto \
    yandex/cloud/api/operation.proto \
    google/rpc/status.proto \
    yandex/cloud/operation/operation.proto \
    yandex/cloud/validation.proto \
    yandex/cloud/ai/stt/v3/stt_service.proto \
    yandex/cloud/ai/stt/v3/stt.proto
