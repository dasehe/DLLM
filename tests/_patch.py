# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Replace an orchestrator function in every module where its code lives (orchestrator, orch_base, cl_*,
api_http): the Cluster code is spread out and each module keeps its own reference to the name."""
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
