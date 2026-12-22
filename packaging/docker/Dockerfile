# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# DLLM orchestrator in a container, CPU only (RPC nodes do the heavy work). The host network is needed to see the nodes.
#   docker build -f packaging/docker/Dockerfile -t dllm .
FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends python3 libgomp1 libcurl4 ca-certificates && rm -rf /var/lib/apt/lists/* \
    && useradd -m dllm && mkdir /data && chown dllm /data
COPY dllm /opt/dllm/dllm
ENV PYTHONPATH=/opt/dllm PYTHONUNBUFFERED=1 DLLM_NO_FIREWALL=1 DLLM_HOME=/data
USER dllm
WORKDIR /data
VOLUME /data
EXPOSE 8080 11434
ENTRYPOINT ["python3", "-m", "dllm"]
CMD ["--help"]
