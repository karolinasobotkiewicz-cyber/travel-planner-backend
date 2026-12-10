"""Shared collector for the cities in the latest client mail.

Wrocław, Zakopane and Kraków do not use this runner.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
from typing import Iterable, Optional

import pytest

from app.application.services.plan_service import (
    PlanService, _fix367_subregion_of, _fold_place_label,
)
from app.domain.models.plan import ItemType
from app.domain.models.trip_input import TripInput
from app.domain.planner.time_utils import time_to_minutes
from app.domain.validators.client_invariants import audit_plan, _tv
from app.infrastructure.repositories.poi_repository import POIRepository
from tests.mail_gate_checks import GAP_MIN, collect_day_mail_hits
from tests.mail_route_checks import (
    collect_mail_wave_hits, collect_route_defects, collect_shape_defects,
)

_HERE = Path(__file__).resolve().parent
_JSON_ROOT = _HERE.parents[1] / "json_miasta"
_EXCEL = _HERE.parents[0] / "data" / "zakopane.xlsx"

_OUTDOOR = (
    "wodospad", "skaln", "szlak", "rezerwat", "klif", "plaz",
    "wzgórz", "wzgorz", "szczyt", "kulig",
)


def _city_dir(token: str) -> Optional[Path]:
    folded = _fold_place_label(token)
    if not _JSON_ROOT.exists():
        return None
    for path in _JSON_ROOT.iterdir():
        if path.is_dir() and folded in _fold_place_label(path.name):
            return path
    return None


def assert_city_mail_clean(city_token: str, city_label: str) -> None:
    folder = _city_dir(city_token)
    if folder is None or not _EXCEL.exists():
        pytest.skip(f"{city_label} fixtures are not present in this checkout")
    os.environ.setdefault("ORS_ENABLED", "false")
    svc = PlanService(POIRepository(str(_EXCEL)))
    hits: list[str] = []
    for num in range(1, 11):
        path = folder / f"test-{num:02d}.json"
        if not path.exists():
            hits.append(f"J{num} [missing_fixture] {path.name}")
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        with contextlib.redirect_stdout(io.StringIO()):
            plan = svc.generate_plan(TripInput(**payload))
        window = payload.get("daily_time_window") or {}
        group = payload.get("group") or {}
        ctx = {
            "day_start": window.get("start") or "09:00",
            "day_end": window.get("end"),
            "requested_city": city_label,
            "has_car": True,
            "travel_style": payload.get("travel_style"),
            "group_type": group.get("type"),
            "children_age": group.get("children_age"),
            "preferences": payload.get("preferences") or [],
            "date": (payload.get("trip_length") or {}).get("start_date"),
            "audit_leg_distances": True,
        }
        _AUDIT = {
            "distance_vs_coords_mismatch", "hop_vs_coords", "dishonest_leg",
            "anonymous_gap",
        }
        for defect in audit_plan(plan.days, context=ctx):
            if defect.code == "anonymous_gap":
                meta = defect.meta or {}
                if (
                    meta.get("start") is None
                    or meta.get("end") is None
                    or meta["end"] - meta["start"] < GAP_MIN
                ):
                    continue
            if defect.code in _AUDIT:
                hits.append(f"J{num} D{defect.day} [{defect.code}] {defect.message}")
        raw_date = str((payload.get("trip_length") or {}).get("start_date") or "")
        try:
            month = int(raw_date[5:7]) if len(raw_date) >= 7 else 0
        except ValueError:
            month = 0
        winter = month in (11, 12, 1, 2)
        for day in plan.days:
            hits.extend(collect_day_mail_hits(
                num=num, day=day, payload=payload, city=city_label,
            ))
            hits.extend(collect_route_defects(
                num=num, day=day, payload=payload, city=city_label,
            ))
            hits.extend(collect_shape_defects(
                num=num, day=day, payload=payload, city=city_label,
            ))
            hits.extend(collect_mail_wave_hits(
                num=num, day=day, payload=payload, city=city_label,
            ))
            hits.extend(_regional_hits(
                num=num, day=day, city_label=city_label, winter=winter,
            ))
    assert not hits, (
        f"{city_label} client-mail defects remain:\n" + "\n".join(hits)
    )


def _regional_hits(*, num: int, day, city_label: str, winter: bool) -> Iterable[str]:
    hits = []
    counts: dict[str, int] = {}
    short_other = []
    prefer = _fold_place_label(city_label).split("-")[0].split()[0]
    for it in day.items or []:
        if _tv(it) != ItemType.ATTRACTION.value:
            continue
        name = _fold_place_label(getattr(it, "name", "") or "")
        lat, lng = getattr(it, "lat", None), getattr(it, "lng", None)
        try:
            sub = _fix367_subregion_of(float(lat), float(lng), prefer=prefer)
        except (TypeError, ValueError):
            sub = None
        if sub:
            counts[sub] = counts.get(sub, 0) + 1
        st = en = None
        try:
            if getattr(it, "start_time", None) and getattr(it, "end_time", None):
                st = time_to_minutes(it.start_time)
                en = time_to_minutes(it.end_time)
        except Exception:
            st = en = None
        if winter and st is not None and st >= 17 * 60 and any(k in name for k in _OUTDOOR):
            hits.append(
                f"J{num} D{day.day} [winter_outdoor] {getattr(it, 'name', '')} {it.start_time}"
            )
        if sub and st is not None and en is not None and en - st <= 60:
            short_other.append(sub)
    if len(counts) > 1:
        dominant = max(counts, key=counts.get)
        for sub in short_other:
            if sub != dominant:
                hits.append(f"J{num} D{day.day} [town_mix] {sub} during {dominant}")
                break
    return hits
