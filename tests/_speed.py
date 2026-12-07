# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Marca las pruebas de extremo a extremo (arrancan agentes y orquestadores reales con binarios simulados): lentas.
`DLLM_FAST=1` (o `python scripts/run_tests.py --fast`) las omite para iterar rápido; la suite completa las incluye."""
import os
import unittest

slow = unittest.skipIf(os.environ.get("DLLM_FAST") == "1", "E2E lento (DLLM_FAST=1)")
