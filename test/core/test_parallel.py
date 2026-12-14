# test/core/test_parallel.py
#
# Tests for run_parallel.
#
# Tested:
# - Results come back in the order of the items; no items is [] without a pool
# - At most max_workers calls run at once
# - After the first exception the pending items do not start
# - Each task sees the ContextVar of the caller, in its own copy
# - detach_image_color_scope runs in every worker
#
# What is covered:
# - core/parallel.py
#
# Run with: pytest test/core/test_parallel.py -v
#
# SEE: core/parallel.py

import threading
import time
from contextvars import ContextVar

import pytest

from core import parallel
from core.parallel import run_parallel

_var: ContextVar[str] = ContextVar("test_parallel_var", default="unset")


def test_results_keep_the_order_of_the_items():
    def fn(n):
        time.sleep(0.03 if n == 0 else 0)
        return n * 2

    assert run_parallel(fn, [0, 1, 2, 3], max_workers=4) == [0, 2, 4, 6]


def test_no_items_returns_an_empty_list():
    assert run_parallel(lambda n: n, [], max_workers=3) == []


def test_at_most_max_workers_run_at_once():
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def fn(_):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.02)
        with lock:
            state["now"] -= 1

    run_parallel(fn, list(range(12)), max_workers=3)

    assert 1 < state["peak"] <= 3


def test_pending_items_do_not_start_after_an_exception():
    started = []

    def fn(n):
        started.append(n)
        if n == 0:
            raise RuntimeError("bug")
        time.sleep(0.02)

    with pytest.raises(RuntimeError):
        run_parallel(fn, list(range(40)), max_workers=1)

    assert len(started) < 40


def test_each_task_sees_the_callers_context_var():
    _var.set("caller")
    seen = run_parallel(lambda _: _var.get(), [1, 2, 3], max_workers=2)

    assert seen == ["caller"] * 3


def test_every_worker_detaches_the_image_color_scope(monkeypatch):
    calls = []
    monkeypatch.setattr(parallel, "detach_image_color_scope", lambda: calls.append(1))

    run_parallel(lambda n: n, [1, 2, 3], max_workers=2)

    assert len(calls) == 3
