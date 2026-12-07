# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Sustituir una función del orquestador en todos los módulos donde vive su código (orchestrator, orch_base, cl_*,
api_http): el código de Cluster está repartido y cada módulo guarda su propia referencia al nombre."""
import contextlib
import sys
from unittest import mock

PREFIXES = ("dllm.orchestrator", "dllm.orch_base", "dllm.cl_", "dllm.api_http")


@contextlib.contextmanager
def patch_orch(name, value):
    with contextlib.ExitStack() as st:
        original = None
        for mname, mod in list(sys.modules.items()):
            if mod is None or not mname.startswith(PREFIXES) or not hasattr(mod, name):
                continue
            cur = getattr(mod, name)
            original = cur if original is None else original
            if cur is original:
                st.enter_context(mock.patch.object(mod, name, value))
        yield value
