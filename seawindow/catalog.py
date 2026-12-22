"""바뀌지 않는 목록: 장소, 예보 모델, 작업 중지 기준."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Spot:
    id: str
    name: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Station:
    """예보를 채점할 때 정답으로 쓰는 관측소."""

    id: str
    name: str
    lat: float
    lon: float
    limits: tuple[float, ...]  # 성적표에서 고를 수 있는 바람 기준 m/s
    usual_limit: float


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    wind: float | None  # 평균풍속 m/s
    gust: float | None  # 순간풍속(돌풍) m/s
    wave: float | None  # 파고 m
    basis: str


SPOTS = (
    Spot("bukhang", "부산 북항", 35.105, 129.060),
    Spot("gamcheon", "감천항", 35.055, 129.000),
    Spot("sinhang", "부산신항", 35.050, 128.790),
    Spot("oryukdo", "오륙도 앞바다", 35.070, 129.150),
)

# 공항 정시 관측은 누구나 받을 수 있지만 육지라 센 바람이 드물다. 인증키를 넣으면 바다 바로 곁의 가덕도로도 채점한다.
# 부산과 부산항신항 조위관측소는 항구 안쪽이라 바람이 약하게 잡혀 쓰지 않는다. 2026-12-08 20시에 가덕도가 11.9m/s,
# 김해공항이 10.3m/s일 때 두 곳은 1~5m/s였다.
AIRPORT = Station("RKPK", "김해공항", 35.1795, 128.9382, limits=(6, 7, 8, 10), usual_limit=7)
GADEOK = Station("DT_0063", "가덕도", 35.0242, 128.8109, limits=(8, 10, 12, 14), usual_limit=10)
STATIONS = (AIRPORT, GADEOK)

# 키는 Open-Meteo가 쓰는 모델 이름이다. 서로 다른 기관이 따로 계산한 예보라서 의견이 갈리는 정도를 볼 수 있다.
# 일본만 이어 붙인 예보(jma_seamless)를 쓰지 않는다. 사흘 전 예보부터 5km 모델이 55km 모델로 말없이 바뀌는데,
# 그 격자의 중심이 바다 위라서 김해공항에서 잰 평균 오차가 1.4m/s에서 3.2m/s로 뛴다.
WIND_MODELS = {
    "ecmwf_ifs": "유럽 ECMWF",
    "gfs_seamless": "미국 NCEP",
    "icon_seamless": "독일 DWD",
    "jma_msm": "일본 JMA",
    "ukmo_seamless": "영국 UKMO",
}
WAVE_MODELS = {
    "ecmwf_wam": "유럽 ECMWF",
    "ncep_gfswave016": "미국 NCEP",
    "gwam": "독일 DWD",
    "meteofrance_wave": "프랑스 MF",
}

# 기상청은 Open-Meteo에 없어서 따로 받는다. 지난 예보를 주지 않으므로 받기 시작한 날부터 쌓인다.
KMA = "kma"
MODEL_NAME = {KMA: "한국 기상청"} | WIND_MODELS | WAVE_MODELS

LEAD_DAYS = (1, 2, 3)  # 며칠 전에 나온 예보를 채점할지

PRESETS = (
    Preset(
        "barge",
        "바지선 공사",
        wind=15,
        gust=None,
        wave=1.5,
        basis="KOSHA GUIDE C-2-2020: 풍속 15m/s 이상이면 중지, 한계 파고는 바지선 크기에 따라 1.5~3.0m(엄격한 쪽을 씀)",
    ),
    Preset(
        "cargo",
        "항만 하역",
        wind=14,
        gust=16,
        wave=3.0,
        basis="해양수산부 항만하역 통합 안전 매뉴얼(2021): 순간풍속 16m/s, 바람 14m/s, 파고 3m",
    ),
    Preset(
        "crane-run",
        "타워크레인 운전",
        wind=None,
        gust=15,
        wave=None,
        basis="산업안전보건기준에 관한 규칙 제37조: 순간풍속 15m/s를 넘으면 운전 중지",
    ),
    Preset(
        "crane-setup",
        "타워크레인 설치·해체",
        wind=None,
        gust=10,
        wave=None,
        basis="산업안전보건기준에 관한 규칙 제37조: 순간풍속 10m/s를 넘으면 설치·수리·점검·해체 중지",
    ),
    Preset(
        "steel",
        "철골 작업",
        wind=10,
        gust=None,
        wave=None,
        basis="산업안전보건기준에 관한 규칙 제383조: 풍속 10m/s 이상이면 중지(비와 눈 기준은 따로 확인)",
    ),
)


def spot(spot_id: str) -> Spot | None:
    return next((s for s in SPOTS if s.id == spot_id), None)


def station(station_id: str) -> Station | None:
    return next((s for s in STATIONS if s.id == station_id), None)
