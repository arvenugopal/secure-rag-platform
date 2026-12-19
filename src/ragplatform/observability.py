"""Structured JSON logging (no request bodies) and a small Prometheus-format metrics registry."""

from __future__ import annotations

import json
import logging
import threading
from collections import defaultdict

_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


class JsonFormatter(logging.Formatter):
    SAFE_EXTRAS = (
        "request_id",
        "path",
        "status",
        "duration_ms",
        "tenant_id",
        "document_id",
        "provider",
        "error",
        "attempt",
    )

    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, object] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in self.SAFE_EXTRAS:
            if hasattr(record, key):
                data[key] = getattr(record, key)
        return json.dumps(data)


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


def _labels(labels: dict[str, str] | None) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
    return "{" + inner + "}"


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[str, float] = defaultdict(float)
        self.hist: dict[str, list[float]] = {}

    def inc(self, name: str, labels: dict[str, str] | None = None, value: float = 1.0) -> None:
        with self._lock:
            self.counters[f"rag_{name}{_labels(labels)}"] += value

    def observe(self, name: str, seconds: float) -> None:
        with self._lock:
            series = self.hist.setdefault(f"rag_{name}", [0.0] * (len(_BUCKETS) + 2))
            for i, bound in enumerate(_BUCKETS):
                if seconds <= bound:
                    series[i] += 1
            series[-2] += 1  # count
            series[-1] += seconds  # sum

    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            for key, value in sorted(self.counters.items()):
                lines.append(f"{key} {value}")
            for name, series in sorted(self.hist.items()):
                for i, bound in enumerate(_BUCKETS):
                    lines.append(f'{name}_bucket{{le="{bound}"}} {series[i]}')
                lines.append(f'{name}_bucket{{le="+Inf"}} {series[-2]}')
                lines.append(f"{name}_count {series[-2]}")
                lines.append(f"{name}_sum {round(series[-1], 6)}")
        return "\n".join(lines) + "\n"
