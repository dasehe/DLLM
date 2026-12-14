# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
# UNTESTED: draft (there is no Docker in the development environment). DLLM orchestrator in a container.
# RPC distribution needs the host network (network_mode: host) and, to use the GPU, the GPU runtime.
#   docker build -f packaging/docker/Dockerfile -t dllm .
FROM python:3.12-slim
COPY dllm /opt/dllm/dllm
ENV PYTHONPATH=/opt/dllm PYTHONUNBUFFERED=1 DLLM_NO_FIREWALL=1
RUN useradd -m dllm
USER dllm
VOLUME /home/dllm/.config
EXPOSE 8080 11434
ENTRYPOINT ["python3", "-m", "dllm"]
CMD ["--help"]
