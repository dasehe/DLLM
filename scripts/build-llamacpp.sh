#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# Builds llama.cpp with RPC support. Use the SAME build on the orchestrator and on every node.
# Usage: ./build-llamacpp.sh [cuda|vulkan|cpu]   (default: cpu)  ·  output in ./llama.cpp/build/bin
set -euo pipefail
BACKEND="${1:-cpu}"
sudo apt-get install -y git cmake build-essential libcurl4-openssl-dev >/dev/null 2>&1 || true
[ -d llama.cpp ] || git clone https://github.com/ggml-org/llama.cpp
cd llama.cpp
[ -n "${LLAMA_REF:-}" ] && git checkout "$LLAMA_REF"   # pin a version so that all nodes match
FLAGS="-DGGML_RPC=ON -DCMAKE_BUILD_TYPE=Release"
case "$BACKEND" in
  cuda)   FLAGS="$FLAGS -DGGML_CUDA=ON" ;;
  vulkan) FLAGS="$FLAGS -DGGML_VULKAN=ON" ;;
esac
cmake -B build $FLAGS
# the RPC server is called ggml-rpc-server in recent llama.cpp and rpc-server in old versions
cmake --build build --config Release -j"$(nproc)" --target llama-server ggml-rpc-server \
  || cmake --build build --config Release -j"$(nproc)" --target llama-server rpc-server
echo "Done: $(pwd)/build/bin  ->  dllm agent --bin-dir $(pwd)/build/bin ..."
git rev-parse --short HEAD
