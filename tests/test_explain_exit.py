# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""When llama-server dies at load time the panel must show the real cause, not the stack trace printed at the end of the crash."""
import os
import sys
import unittest
from collections import deque
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import cl_engine  # noqa: E402

TRACE = [
    "/home/admin/DLLM/llama.cpp/llama-b13304-cuda/llama-b13304/libllama-server-impl.so(_ZN19server_context_impl10load_modelER13common_params+0x82d) [0x7fdddde1c6ed]",
    "/home/admin/DLLM/llama.cpp/llama-b13304-cuda/llama-b13304/libllama-server-impl.so(+0x11f3fe) [0x7fddddd1f3fe]",
    "/usr/lib/x86_64-linux-gnu/libc.so.6(__libc_start_main+0x88) [0x7fdddd42a718]",
    "/home/admin/DLLM/llama.cpp/llama-b13304-cuda/llama-b13304/llama-server(+0x12a5) [0x5a5d3edbb2a5]",
]


def explain(lines, ctx=8128):
    me = NS(logbuf=deque(lines), ctx=ctx)
    cls = [c for c in vars(cl_engine).values() if isinstance(c, type) and "_explain_exit" in vars(c)][0]
    me._FRAME = cls._FRAME
    me._GENERIC_EXIT = cls._GENERIC_EXIT
    return cls._explain_exit(me)


class Explain(unittest.TestCase):
    def test_the_generic_last_line_does_not_hide_the_real_cause_and_a_missing_tensor_suggests_another_file(self):
        # what llama.cpp b13418 prints for a 2023 Mixtral GGUF (one tensor per expert)
        msg = explain(["0.00.050.909 E llama_model_load: error loading model: check_tensor_dims: tensor 'blk.0.ffn_down_exps.weight' not found",
                       "0.00.050.967 E common_fit_params: encountered an error while trying to fit params to free device memory: failed to load model",
                       "0.00.078.193 E llama_model_load: error loading model: check_tensor_dims: tensor 'blk.0.ffn_down_exps.weight' not found",
                       "0.00.078.510 E srv  server_run_i: exiting due to model loading error"])
        self.assertIn("tensor 'blk.0.ffn_down_exps.weight' not found", msg)
        self.assertNotIn("exiting due to model loading error", msg)
        self.assertIn("download a recent GGUF", msg)

    def test_out_of_memory_is_named_and_the_context_is_suggested(self):
        msg = explain(["load_tensors: offloaded 11/36 layers", "ggml_backend_cuda_buffer_type_alloc_buffer: allocating 1856.00 MiB on device 0: cudaMalloc failed: out of memory",
                       "llama_init_from_model: failed to allocate compute buffers"] + TRACE)
        self.assertIn("not enough memory", msg)
        self.assertIn("cudaMalloc failed", msg)
        self.assertIn("8128", msg)
        self.assertNotIn(".so", msg)

    def test_other_errors_show_the_error_line_and_never_the_frames(self):
        msg = explain(["srv load_model: loading model", "error: failed to load model 'x.gguf'"] + TRACE)
        self.assertEqual(msg, "llama-server exited: error: failed to load model 'x.gguf'")

    def test_only_a_stack_trace_says_so(self):
        self.assertIn("no message in its output", explain(TRACE))


if __name__ == "__main__":
    unittest.main()
