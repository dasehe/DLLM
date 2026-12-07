# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
# SIN PROBAR: borrador (no hay Docker en el entorno de desarrollo). Orquestador de DLLM en un contenedor.
# El reparto por RPC necesita red del equipo (network_mode: host) y, para usar la GPU, el runtime de la GPU.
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
