"""Lightweight stage timing helpers used to profile the processing pipeline."""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Dict, Optional


@contextmanager
def stage_timer(label: str, results: Optional[Dict[str, float]] = None):
    """Time a pipeline stage; prints a DEBUG line and optionally stores ms."""
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"TIMING | {label}: {elapsed_ms:.1f} ms")
        if results is not None:
            results[label] = elapsed_ms


def report_timings(results: Dict[str, float]) -> float:
    """Print a summary and return the total milliseconds."""
    total = sum(results.values())
    for label, ms in results.items():
        print(f"TIMING |   - {label}: {ms:.1f} ms")
    print(f"TIMING | TOTAL pipeline: {total:.1f} ms")
    return total
