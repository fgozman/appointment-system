"""Prometheus metrics in the text exposition format, without extra dependencies
(DEPLOYMENT.md 13.1). The process-wide `REGISTRY` holds what both the API and the worker
record; each serves it on its own `/metrics` (API: port 8000, worker: 9100; private).

Labels carry route templates, node, job and channel names only, never ids or personal data.
Values live per process; the API image runs one uvicorn process per container, so a scrape
covers the whole container (DEPLOYMENT.md 3.2, 13.1).
"""

import threading
from collections.abc import Sequence

LabelValues = tuple[str, ...]
DEFAULT_BUCKETS = (0.05, 0.1, 0.25, 0.3, 0.5, 1.0, 2.5, 5.0, 10.0)


def _format_labels(names: Sequence[str], values: Sequence[str]) -> str:
    if not names:
        return ""
    escaped = (v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") for v in values)
    return "{" + ",".join(f'{n}="{v}"' for n, v in zip(names, escaped, strict=True)) + "}"


class _Metric:
    kind = ""

    def __init__(self, name: str, help_text: str, labels: Sequence[str]) -> None:
        self.name = name
        self.help = help_text
        self.labels = tuple(labels)
        self._lock = threading.Lock()

    def _key(self, labels: dict[str, str]) -> LabelValues:
        if set(labels) != set(self.labels):
            raise ValueError(f"{self.name} takes labels {self.labels}, got {sorted(labels)}")
        return tuple(str(labels[name]) for name in self.labels)

    def header(self) -> list[str]:
        return [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]

    def samples(self) -> list[str]:
        raise NotImplementedError


class Counter(_Metric):
    kind = "counter"

    def __init__(self, name: str, help_text: str, labels: Sequence[str] = ()) -> None:
        super().__init__(name, help_text, labels)
        self._values: dict[LabelValues, float] = {}

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def value(self, **labels: str) -> float:
        return self._values.get(self._key(labels), 0.0)

    def samples(self) -> list[str]:
        return [
            f"{self.name}{_format_labels(self.labels, key)} {value}"
            for key, value in sorted(self._values.items())
        ]


class Gauge(Counter):
    kind = "gauge"

    def set(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = value


class Histogram(_Metric):
    kind = "histogram"

    def __init__(
        self,
        name: str,
        help_text: str,
        labels: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> None:
        super().__init__(name, help_text, labels)
        self.buckets = tuple(sorted(buckets))
        self._counts: dict[LabelValues, list[int]] = {}
        self._sums: dict[LabelValues, float] = {}

    def observe(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            counts = self._counts.setdefault(key, [0] * (len(self.buckets) + 1))
            for index, bound in enumerate(self.buckets):
                if value <= bound:
                    counts[index] += 1
            counts[-1] += 1  # +Inf
            self._sums[key] = self._sums.get(key, 0.0) + value

    def samples(self) -> list[str]:
        lines = []
        names = (*self.labels, "le")
        for key, counts in sorted(self._counts.items()):
            bounds = [*(str(float(b)) for b in self.buckets), "+Inf"]
            lines += [
                f"{self.name}_bucket{_format_labels(names, (*key, bound))} {count}"
                for bound, count in zip(bounds, counts, strict=True)
            ]
            lines.append(f"{self.name}_count{_format_labels(self.labels, key)} {counts[-1]}")
            lines.append(f"{self.name}_sum{_format_labels(self.labels, key)} {self._sums[key]}")
        return lines


class Registry:
    def __init__(self) -> None:
        self._metrics: list[_Metric] = []

    def _add[M: _Metric](self, metric: M) -> M:
        self._metrics.append(metric)
        return metric

    def counter(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Counter:
        return self._add(Counter(name, help_text, labels))

    def gauge(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Gauge:
        return self._add(Gauge(name, help_text, labels))

    def histogram(
        self,
        name: str,
        help_text: str,
        labels: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> Histogram:
        return self._add(Histogram(name, help_text, labels, buckets))

    def render(self) -> str:
        lines: list[str] = []
        for metric in self._metrics:
            lines += metric.header() + metric.samples()
        return "\n".join(lines) + "\n"


REGISTRY = Registry()

HTTP_REQUESTS = REGISTRY.counter(
    "appointments_http_requests_total",
    "API requests by method, route template and status.",
    ("method", "route", "status"),
)
HTTP_DURATION = REGISTRY.histogram(
    "appointments_http_request_duration_seconds",
    "API request duration by method and route template.",
    ("method", "route"),
)
MODEL_CALLS = REGISTRY.counter(
    "appointments_model_calls_total",
    "Language model calls by node and outcome (ok, unavailable, invalid).",
    ("node", "outcome"),
)
MODEL_ESCALATIONS = REGISTRY.counter(
    "appointments_model_escalations_total",
    "Escalation model requests by node.",
    ("node",),
)
NOTIFICATIONS = REGISTRY.counter(
    "appointments_notifications_total",
    "Notification outcomes by channel and status (sent, failed, delivered).",
    ("channel", "status"),
)
WEBHOOK_DEAD_LETTERS = REGISTRY.counter(
    "appointments_webhook_dead_letters_total", "Webhook deliveries that went dead."
)
DUE_LAG = REGISTRY.gauge(
    "appointments_worker_due_lag_seconds",
    "Age of the oldest due row not yet handled, by queue (reminders, waitlist_offers).",
    ("queue",),
)
