"""프로메테우스가 읽어 가는 숫자. 수집 상태는 요청이 올 때마다 DB에서 센다."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy.engine import Engine

from ..collect import ACTUAL, KOREA, LEAD, SEA, WAVE, WIND, known_sources
from ..config import Settings
from ..status import list_status

LABEL = {
    WIND: "wind_forecast",
    WAVE: "wave_forecast",
    ACTUAL: "observation",
    LEAD: "lead_forecast",
    KOREA: "korea_forecast",
    SEA: "sea_observation",
}


class Metrics:
    def __init__(self, engine: Engine, settings: Settings, clock: Callable[[], datetime]) -> None:
        self._engine, self._settings, self._clock = engine, settings, clock
        self._registry = CollectorRegistry()
        self._requests = Counter("seawindow_http_requests", "처리한 요청", ["path", "status"], registry=self._registry)
        self._seconds = Histogram("seawindow_http_request_seconds", "요청 처리 시간", ["path"], registry=self._registry)
        self._registry.register(self)

    def record(self, path: str, status: int, seconds: float) -> None:
        self._requests.labels(path, str(status)).inc()
        self._seconds.labels(path).observe(seconds)

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self._registry), CONTENT_TYPE_LATEST

    def collect(self) -> Iterator[GaugeMetricFamily]:
        up = GaugeMetricFamily("seawindow_source_up", "수집원이 살아 있으면 1", labels=["source"])
        age = GaugeMetricFamily("seawindow_source_age_seconds", "마지막으로 성공한 뒤 지난 시간", labels=["source"])
        failures = GaugeMetricFamily("seawindow_source_failures", "이어진 실패 횟수", labels=["source"])
        elapsed = GaugeMetricFamily("seawindow_source_fetch_seconds", "마지막 수집에 걸린 시간", labels=["source"])
        now = self._clock()
        with self._engine.connect() as conn:
            names = known_sources(conn, self._settings)
            for source in list_status(conn, names, now, self._settings.stale_hours):
                label = [LABEL[source.name]]
                up.add_metric(label, 0 if source.down else 1)
                failures.add_metric(label, source.failures)
                if source.last_ok:
                    age.add_metric(label, (now - source.last_ok).total_seconds())
                if source.elapsed_ms is not None:
                    elapsed.add_metric(label, source.elapsed_ms / 1000)
        yield from (up, age, failures, elapsed)

    def describe(self) -> list:
        return []  # 등록할 때 DB를 읽지 않게 한다
