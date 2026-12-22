"""명령줄 입구.

python -m seawindow run       수집과 화면을 함께 켠다(내 컴퓨터에서 쓸 때)
python -m seawindow web       화면만 켠다(서버)
python -m seawindow worker    수집만 돌린다(서버)
python -m seawindow collect   한 번만 수집한다. 하나라도 실패하면 종료 코드가 1이다
python -m seawindow score     예보 성적을 글자로 보여 준다
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import socket
import sys
import threading
import time
import webbrowser
from datetime import UTC, datetime
from pathlib import Path

import httpx
import uvicorn

from . import APP, db
from .catalog import AIRPORT, STATIONS
from .catalog import station as find_station
from .collect import run_all
from .config import Settings, load_settings
from .score import build_report
from .sources.http import new_client
from .web.app import create_app
from .worker import Worker

log = logging.getLogger("seawindow")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="seawindow", description="해상작업 시간표")
    parser.add_argument("command", choices=["run", "web", "worker", "collect", "score"])
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않는다")
    parser.add_argument("--lead", type=int, default=1, help="score: 며칠 전 예보를 채점할지(기본 1)")
    parser.add_argument("--limit", type=float, help="score: 센 바람으로 볼 기준 m/s")
    parser.add_argument("--station", default=AIRPORT.id, choices=[s.id for s in STATIONS], help="score: 관측소")
    args = parser.parse_args(argv)

    settings = load_settings()
    _set_up_logging(settings.data_dir / "logs")
    engine = db.connect(settings.database_url)

    if args.command == "collect":
        with new_client() as client:
            return 0 if all(r.ok for r in run_all(engine, client, settings)) else 1
    if args.command == "score":
        place = find_station(args.station)
        with engine.connect() as conn:
            _print_report(build_report(conn, place, args.lead, args.limit or place.usual_limit, datetime.now(UTC)))
        return 0
    if args.command == "worker":
        Worker(engine, settings).run()
        return 0
    return _serve(engine, settings, with_worker=args.command == "run", open_browser=not args.no_browser)


def _serve(engine, settings: Settings, *, with_worker: bool, open_browser: bool) -> int:
    if with_worker and _already_running(f"http://{settings.host}:{settings.port}"):
        print("\n  이미 켜져 있어요. 켜 둔 화면을 열게요.\n", flush=True)
        if open_browser:
            webbrowser.open(f"http://{settings.host}:{settings.port}")
        return 0
    port = _free_port(settings.host, settings.port) if with_worker else settings.port
    worker = Worker(engine, settings)
    if with_worker:
        worker.start()
        address = f"http://{settings.host}:{port}"
        print(f"\n  해상작업 시간표: {address}\n  끄려면 이 창을 닫으세요.\n", flush=True)
        if open_browser:
            threading.Thread(target=_open_when_ready, args=(address,), daemon=True).start()
    app = create_app(engine, settings, on_new_key=worker.hurry)
    uvicorn.run(app, host=settings.host, port=port, log_level="warning")
    return 0


def _already_running(address: str) -> bool:
    """두 번 켜면 수집도 두 번 돌아서, 먼저 켠 것이 있는지 확인한다."""
    try:
        return httpx.get(f"{address}/livez", timeout=1).json().get("app") == APP
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def _free_port(host: str, wanted: int) -> int:
    """이미 쓰는 포트면 다음 번호를 찾는다."""
    for port in range(wanted, wanted + 20):
        with socket.socket() as probe:
            try:
                probe.bind((host, port))
            except OSError:
                continue
            return port
    raise SystemExit(f"{wanted}번부터 20개 포트가 모두 쓰이고 있어요")


def _open_when_ready(address: str) -> None:
    for _ in range(50):
        try:
            httpx.get(f"{address}/livez", timeout=1)
        except httpx.HTTPError:
            time.sleep(0.2)
        else:
            webbrowser.open(address)
            return


def _set_up_logging(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    to_file = logging.handlers.RotatingFileHandler(
        folder / "seawindow.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(), to_file],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 요청 주소마다 한 줄씩 남는 것을 막는다


def _print_report(report) -> None:
    if not report.scores:
        print("채점할 자료가 아직 없어요. 먼저 collect를 실행하세요.")
        return
    print(
        f"{report.lead_day}일 전 예보, {report.hours}시간 비교, 실제로 {report.limit:g}m/s 이상 분 시간 {report.windy}"
    )
    for s in report.scores:
        error = f"평균 오차 {s.mean_error:.2f}m/s" if s.mean_error is not None else ""
        print(
            f"  {s.name}: 잡음 {s.caught}, 놓침 {s.missed}, 괜히 멈춤 {s.false_stop}, 적중률 {s.accuracy:.1%} {error}"
        )


if __name__ == "__main__":
    sys.exit(main())
