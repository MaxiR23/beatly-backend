# INFO: Runs one function over many items with a bounded pool of threads.

# services/recommendations_service.py and services/onboarding_service.py keep
# their own copy of this logic (_parallel and _in_worker): moving them here
# would change those services and break the monkeypatch targets of their
# tests, which docs/api/onboarding.md leaves for a separate issue. This
# module has the same semantics and is used by POST /ai/resolve-tracks only.

import contextvars
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

from core.image_color_scope import detach_image_color_scope

T = TypeVar("T")


def run_parallel(
    fn: Callable[[T], object], items: Sequence[T], *, max_workers: int
) -> list:
    # One executor per call (a per-process pool would queue the calls of
    # different users inside each other's provider budget). Each task runs in
    # its own copy of the request's context, so the provider budget applies;
    # Context.run does not allow two threads in one Context.
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, _in_worker, fn, item)
            for item in items
        ]
        try:
            return [future.result() for future in futures]
        finally:
            # After the first exception the pending calls do not start; the
            # ones already running end bounded by the budget.
            for future in futures:
                future.cancel()


def _in_worker(fn: Callable[[T], object], item: T) -> object:
    # The models a worker builds and caches are not the response: their
    # images must not be noted in the request's color scope.
    detach_image_color_scope()
    return fn(item)
