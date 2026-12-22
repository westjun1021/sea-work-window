"""화면과 API."""

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Self

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import Connection, Engine
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .. import APP, __version__, words
from ..catalog import AIRPORT, GADEOK, LEAD_DAYS, SPOTS, STATIONS, Spot, Station
from ..catalog import spot as find_spot
from ..catalog import station as find_station
from ..collect import KOREA, SEA, known_sources
from ..config import Settings, clean_key, save_key
from ..db import alert, fetch_log, notified_plan, observation, upsert, watch, work_type
from ..plan import Work, build_plan, get_work, list_works
from ..score import PERIODS, build_report
from ..status import count_rows, list_status
from . import view
from .metrics import Metrics

HERE = Path(__file__).parent
MAX_CUSTOM_WORKS = 30

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; font-src https://fonts.gstatic.com; "
        "style-src 'self' https://fonts.googleapis.com; style-src-attr 'unsafe-inline'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class WorkInput(BaseModel):
    """직접 만드는 작업 기준."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=20)
    wind: float | None = Field(None, ge=1, le=40)
    gust: float | None = Field(None, ge=1, le=60)
    wave: float | None = Field(None, ge=0.1, le=10)
    min_hours: int = Field(2, ge=1, le=24)
    day_only: bool = False

    @model_validator(mode="after")
    def _needs_a_limit(self) -> Self:
        if self.wind is None and self.gust is None and self.wave is None:
            raise ValueError("바람, 돌풍, 파고 중 하나는 기준을 넣어야 해요")
        return self


class KeyInput(BaseModel):
    key: str = Field(max_length=400)


class WatchInput(BaseModel):
    spot: str
    work: str
    on: bool


def create_app(
    engine: Engine,
    settings: Settings,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    on_new_key: Callable[[], None] = lambda: None,
) -> FastAPI:
    app = FastAPI(title="해상작업 시간표 API", version=__version__, docs_url="/api/docs", redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    if settings.host in {"127.0.0.1", "localhost"}:
        # 내 컴퓨터에서만 쓰는 서버다. 다른 사이트가 도메인을 속여 접근하지 못하게 주소를 확인한다
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    templates = Jinja2Templates(HERE / "templates")
    templates.env.globals.update(words=words, asset_version=_asset_version(), read_only=settings.read_only)
    metrics = Metrics(engine, settings, clock)

    def db():
        with engine.begin() as conn:
            yield conn

    Db = Annotated[Connection, Depends(db)]

    def editable() -> None:
        if settings.read_only:
            raise HTTPException(403, "공개 서버에서는 기준을 바꿀 수 없어요")

    @app.middleware("http")
    async def observe(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        metrics.record(getattr(route, "path", "기타"), response.status_code, time.perf_counter() - started)
        if not request.url.path.startswith("/api/docs"):  # 문서 화면은 바깥 스크립트를 쓴다
            response.headers.update(SECURITY_HEADERS)
        return response

    def page(request: Request, conn: Connection, name: str, **values) -> HTMLResponse:
        portal = {KOREA, SEA} & set(known_sources(conn, settings))  # 쓰는 자료의 출처를 화면 아래에 적는다
        shared = {"has_key": settings.data_key() is not None, "from_portal": bool(portal)}
        return templates.TemplateResponse(request, name, {**shared, **values})

    remembered: dict[int | None, str] = {}

    def trust(conn: Connection) -> str:
        """채점은 0.1초쯤 걸려서, 새 자료를 받았을 때만 다시 센다."""
        latest = conn.execute(select(func.max(fetch_log.c.id))).scalar()
        if latest not in remembered:
            place, _ = _choose_station(conn, "")
            reports = [build_report(conn, place, lead, place.usual_limit, clock()) for lead in LEAD_DAYS]
            remembered.clear()
            remembered[latest] = view.trust(place, reports)
        return remembered[latest]

    # --- 화면 ---

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def plan_page(request: Request, conn: Db, spot: str = "", work: str = "", day: bool | None = None):
        works = list_works(conn)
        place, chosen = _choose(works, spot, work)
        plan = build_plan(conn, place, chosen, clock(), day_only=day)
        watching = conn.execute(
            select(watch.c.spot).where(watch.c.spot == place.id, watch.c.work_id == chosen.id)
        ).first()
        return page(
            request,
            conn,
            "plan.html",
            spots=SPOTS,
            works=works,
            plan=plan,
            headline=view.headline(plan),
            rows=view.day_rows(plan),
            sun=view.sun_bar(plan),
            chart=view.chart_data(plan),
            trust=trust(conn),
            watching=watching is not None,
        )

    @app.get("/score", response_class=HTMLResponse, include_in_schema=False)
    def score_page(
        request: Request,
        conn: Db,
        station: str = "",
        lead: Annotated[int, Query(ge=1, le=3)] = 1,
        limit: Annotated[float | None, Query(ge=3, le=20)] = None,
        days: Annotated[int, Query(ge=1, le=90)] = PERIODS[0],
    ):
        place, choices = _choose_station(conn, station)
        report = build_report(conn, place, lead, limit or place.usual_limit, clock(), days)
        return page(
            request,
            conn,
            "score.html",
            report=report,
            headline=view.score_headline(report),
            left_out=view.left_out(report),
            station=place,
            stations=choices,
            is_airport=place is AIRPORT,
            limits=sorted({*place.limits, report.limit}),
            days=days,
            periods=sorted({*PERIODS, days}, reverse=True),
        )

    @app.get("/limits", response_class=HTMLResponse, include_in_schema=False)
    def limits_page(request: Request, conn: Db):
        return page(request, conn, "limits.html", works=list_works(conn))

    @app.get("/status", response_class=HTMLResponse, include_in_schema=False)
    def status_page(request: Request, conn: Db):
        recent = conn.execute(select(alert).order_by(alert.c.id.desc()).limit(30)).all()
        return page(
            request,
            conn,
            "status.html",
            sources=list_status(conn, known_sources(conn, settings), clock(), settings.stale_hours),
            rows=count_rows(conn),
            alerts=recent,
            every=settings.collect_minutes,
        )

    # --- API ---

    @app.get("/api/plan", summary="장소와 작업에 맞는 72시간 시간표")
    def plan_api(conn: Db, spot: str = "", work: str = "", day: bool | None = None):
        place, chosen = _choose(list_works(conn), spot, work)
        plan = build_plan(conn, place, chosen, clock(), day_only=day)
        summary = view.headline(plan)
        return {
            "spot": {"id": place.id, "name": place.name},
            "work": {"id": chosen.id, "name": chosen.name, "limits": dict(chosen.limits.items())},
            "summary": f"{summary.title}. {summary.detail}",
            "windows": [{"start": w.start, "end": w.end, "hours": w.hours} for w in plan.windows],
            "forecast_seen_at": plan.seen_at,
            **view.chart_data(plan),
        }

    @app.get("/api/score", summary="예보 성적표")
    def score_api(
        conn: Db,
        station: str = "",
        lead: Annotated[int, Query(ge=1, le=3)] = 1,
        limit: Annotated[float | None, Query(ge=3, le=20)] = None,
        days: Annotated[int, Query(ge=1, le=90)] = PERIODS[0],
    ):
        place, _ = _choose_station(conn, station)
        report = build_report(conn, place, lead, limit or place.usual_limit, clock(), days)
        return {
            "station": {"id": place.id, "name": place.name},
            "days": days,
            "lead_day": lead,
            "limit": report.limit,
            "first": report.first,
            "last": report.last,
            "strongest": report.strongest,
            "waiting": report.waiting,
            "scores": [
                {
                    "name": s.name,
                    "kind": s.kind,
                    "hours": s.hours,
                    "windy": s.windy,
                    "caught": s.caught,
                    "missed": s.missed,
                    "false_stop": s.false_stop,
                    "accuracy": round(s.accuracy, 4),
                    "mean_error": None if s.mean_error is None else round(s.mean_error, 3),
                    "bias": None if s.bias is None else round(s.bias, 3),
                }
                for s in report.scores
            ],
        }

    @app.get("/api/alerts", summary="알림 목록(after보다 새로운 것)")
    def alerts_api(conn: Db, after: int = 0):
        rows = conn.execute(select(alert).where(alert.c.id > after).order_by(alert.c.id.desc()).limit(20)).all()
        newest = conn.execute(select(func.coalesce(func.max(alert.c.id), 0))).scalar()
        return {
            "newest": newest,
            "alerts": [{"id": r.id, "kind": r.kind, "title": r.title, "body": r.body} for r in rows],
        }

    @app.put("/api/key", status_code=204, dependencies=[Depends(editable)], summary="공공데이터포털 인증키 넣기")
    def key_api(body: KeyInput):
        key = clean_key(body.key)
        if key is None:
            raise HTTPException(422, "인증키 모양이 아니에요. 포털의 '일반 인증키'를 그대로 붙여 넣어 주세요")
        save_key(settings.env_file, key)
        on_new_key()

    @app.put("/api/watch", status_code=204, dependencies=[Depends(editable)], summary="알림 켜고 끄기")
    def watch_api(conn: Db, body: WatchInput):
        if find_spot(body.spot) is None or get_work(conn, body.work) is None:
            raise HTTPException(404, "없는 장소나 작업이에요")
        if body.on:
            upsert(conn, watch, [{"spot": body.spot, "work_id": body.work}])
        else:
            for table in (watch, notified_plan):
                conn.execute(delete(table).where(table.c.spot == body.spot, table.c.work_id == body.work))

    @app.post("/api/works", status_code=201, dependencies=[Depends(editable)], summary="작업 기준 추가")
    def create_work(conn: Db, body: WorkInput):
        custom = conn.execute(select(func.count()).where(~work_type.c.preset)).scalar()
        if custom >= MAX_CUSTOM_WORKS:
            raise HTTPException(409, f"직접 만드는 기준은 {MAX_CUSTOM_WORKS}개까지예요")
        work_id = f"my-{uuid.uuid4().hex[:8]}"
        conn.execute(work_type.insert().values(id=work_id, preset=False, basis="직접 정한 기준", **body.model_dump()))
        return {"id": work_id}

    @app.put("/api/works/{work_id}", status_code=204, dependencies=[Depends(editable)], summary="작업 기준 수정")
    def update_work(conn: Db, work_id: str, body: WorkInput):
        changed = conn.execute(
            work_type.update().where(work_type.c.id == work_id, ~work_type.c.preset).values(**body.model_dump())
        )
        if not changed.rowcount:
            raise HTTPException(404, "직접 만든 기준만 고칠 수 있어요")
        # 기준이 바뀌면 비교할 계획도 새로 시작한다. 예보가 바뀐 것처럼 알리지 않기 위해서다
        conn.execute(delete(notified_plan).where(notified_plan.c.work_id == work_id))

    @app.delete("/api/works/{work_id}", status_code=204, dependencies=[Depends(editable)], summary="작업 기준 삭제")
    def delete_work(conn: Db, work_id: str):
        removed = conn.execute(delete(work_type).where(work_type.c.id == work_id, ~work_type.c.preset))
        if not removed.rowcount:
            raise HTTPException(404, "직접 만든 기준만 지울 수 있어요")
        for table in (watch, notified_plan):
            conn.execute(delete(table).where(table.c.work_id == work_id))

    # --- 운영 ---

    @app.get("/livez", summary="서버가 살아 있는지")
    def livez(conn: Db):
        conn.execute(text("SELECT 1"))
        return {"ok": True, "app": APP}

    @app.get("/healthz", summary="데이터가 신선한지. 끊긴 수집원이 있으면 503")
    def healthz(conn: Db):
        found = list_status(conn, known_sources(conn, settings), clock(), settings.stale_hours)
        down = [s.name for s in found if s.down]
        waiting = [s.name for s in found if s.last_try is None]
        return JSONResponse({"ok": not down, "down": down, "waiting": waiting}, status_code=503 if down else 200)

    @app.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
    def robots():
        """검색 로봇이 장소, 작업, 기준의 조합을 모두 훑으면 무료 서버가 잠들지 못한다. 첫 화면만 열어 둔다."""
        return "User-agent: *\nAllow: /$\nDisallow: /\n"

    @app.get("/metrics", include_in_schema=False)
    def metrics_page():
        body, content_type = metrics.render()
        return Response(body, media_type=content_type)

    @app.exception_handler(404)
    async def not_found(request: Request, error: HTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": error.detail}, status_code=404)
        return templates.TemplateResponse(request, "missing.html", status_code=404)

    return app


def _choose_station(conn: Connection, wanted: str) -> tuple[Station, list[Station]]:
    """고른 관측소와, 자료가 있어 고를 수 있는 관측소들. 바다 곁의 관측이 충분히 모였으면 그것을 먼저 보여 준다."""
    hours = dict(conn.execute(select(observation.c.station, func.count()).group_by(observation.c.station)).all())
    choices = [s for s in STATIONS if hours.get(s.id)]
    usual = GADEOK if hours.get(GADEOK.id, 0) >= hours.get(AIRPORT.id, 0) / 2 > 0 else AIRPORT
    chosen = find_station(wanted)
    return (chosen if chosen in choices else usual), choices


def _choose(works: list[Work], spot_id: str, work_id: str) -> tuple[Spot, Work]:
    """주소의 값이 비었거나 틀리면 첫 번째 것을 보여 준다."""
    return find_spot(spot_id) or SPOTS[0], next((w for w in works if w.id == work_id), works[0])


def _asset_version() -> str:
    """파일이 바뀌면 브라우저가 새로 받게 주소에 붙이는 값."""
    return str(int(max(f.stat().st_mtime for f in (HERE / "static").iterdir())))
