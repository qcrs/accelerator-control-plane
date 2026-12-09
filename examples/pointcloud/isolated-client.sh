#!/usr/bin/env bash
set -euo pipefail
client_program=$(realpath "$1")
shift
corex_sdk=$(readlink -f "${COREX:-/usr/local/corex-4.4.0}")
mlu_sdk=$(readlink -f "${NEUWARE_HOME:-/usr/local/neuware}")
exec unshare -Ur -m --propagation private bash -eu -c '
  corex_sdk=$1; mlu_sdk=$2; client_program=$3; shift 3
  mount -t tmpfs tmpfs "$corex_sdk"
  mount -t tmpfs tmpfs "$mlu_sdk"
  mount -t tmpfs tmpfs /dev
  test ! -e "$corex_sdk/lib64/libcuda.so.1"
  test ! -e "$mlu_sdk/lib64/libcnrt.so"
  test -z "$(ls -A /dev)"
  echo CLIENT_ACCELERATOR_DEVICES=HIDDEN
  echo CLIENT_VENDOR_SDKS=HIDDEN
  echo CLIENT_NETWORK=HOST_TCP
  exec "$client_program" "$@"
' bash "$corex_sdk" "$mlu_sdk" "$client_program" "$@"
