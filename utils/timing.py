"""Lightweight stage timing helpers used to profile the processing pipeline."""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Dict, Optional

from utils import logconf  # noqa: F401  (installs the root logging handler)

logger = logging.getLogger("clearlytics.timing")


@contextmanager
def stage_timer(label: str, results: Optional[Dict[str, float]] = None):
    """Time a pipeline stage; logs an INFO line and optionally stores ms."""
    start = time.perf_counter()
    try:
        yield
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000
        logger.info("TIMING | %s: %.1f ms", label, elapsed_ms)
        if results is not None:
            results[label] = elapsed_ms


def report_timings(results: Dict[str, float]) -> float:
    """Log a summary and return the total milliseconds."""
    total = sum(results.values())
    for label, ms in results.items():
        logger.info("TIMING |   - %s: %.1f ms", label, ms)
    logger.info("TIMING | TOTAL pipeline: %.1f ms", total)
    return total
