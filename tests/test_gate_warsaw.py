"""Warsaw client-mail gate over the ten JSON fixtures."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from app.application.services.plan_service import PlanService
from app.domain.models.plan import ItemType
from app.domain.models.trip_input import TripInput
from app.domain.planner.time_utils import time_to_minutes
from app.domain.validators.client_invariants import audit_plan, _tv
from app.infrastructure.repositories.poi_repository import POIRepository
from tests.mail_gate_checks import GAP_MIN, OPEN_MAIL_WATCH, collect_day_mail_hits
from tests.mail_route_checks import (
    collect_mail_wave_hits, collect_route_defects, collect_shape_defects,
    collect_trip_defects,
)

_HERE = Path(__file__).resolve().parent
_JSON_DIR = _HERE.parents[1] / "json_miasta" / "Warszawa"
_EXCEL = _HERE.parents[0] / "data" / "zakopane.xlsx"

_EXTRA = {
    "meal_stranded", "dead_span", "short_day", "overlong_stop",
}


@pytest.mark.slow
def test_warsaw_client_mail_defects_are_gone():
    if not _JSON_DIR.exists() or not _EXCEL.exists():
        pytest.skip("Warsaw fixtures are not present in this checkout")
    os.environ.setdefault("ORS_ENABLED", "false")
    svc = PlanService(POIRepository(str(_EXCEL)))
    hits: list[str] = []

    for num in range(1, 11):
        payload = json.loads(
            (_JSON_DIR / f"test-{num:02d}.json").read_text(encoding="utf-8")
        )
        with contextlib.redirect_stdout(io.StringIO()):
            plan = svc.generate_plan(TripInput(**payload))
        window = payload.get("daily_time_window") or {}
        group = payload.get("group") or {}
        ctx = {
            "day_start": window.get("start") or "09:00",
            "day_end": window.get("end"),
            "requested_city": "Warszawa",
            "has_car": True,
            "travel_style": payload.get("travel_style"),
            "group_type": group.get("type"),
            "children_age": group.get("children_age"),
            "preferences": payload.get("preferences") or [],
            "date": (payload.get("trip_length") or {}).get("start_date"),
            "audit_car_model": True,
            "audit_leg_distances": True,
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
            if defect.code in set(OPEN_MAIL_WATCH) | _EXTRA or defect.code == "anonymous_gap":
                hits.append(f"J{num} D{defect.day} [{defect.code}] {defect.message}")

        slow = (
            "senior" in str(group.get("type") or "").lower()
            or str(payload.get("travel_style") or "").lower() in ("relax", "relaxed", "slow")
        )
        for day in plan.days:
            hits.extend(collect_day_mail_hits(
                num=num, day=day, payload=payload, city="Warszawa",
            ))
            hits.extend(collect_route_defects(
                num=num, day=day, payload=payload, city="Warszawa",
            ))
            hits.extend(collect_shape_defects(
                num=num, day=day, payload=payload, city="Warszawa",
            ))
            hits.extend(collect_mail_wave_hits(
                num=num, day=day, payload=payload, city="Warszawa",
            ))
            walk_km = free_min = 0.0
            for item in day.items or []:
                if _tv(item) == ItemType.TRANSIT.value:
                    mode = str(getattr(getattr(item, "mode", None), "value", getattr(item, "mode", "")) or "")
                    if "walk" in mode:
                        walk_km += float(getattr(item, "distance_km", 0) or 0)
                    if "car" in mode and float(getattr(item, "distance_km", 0) or 0) >= 80:
                        hits.append(f"J{num} D{day.day} [insane_hop] {item.distance_km:.1f} km")
                elif _tv(item) == ItemType.FREE_TIME.value:
                    free_min += int(getattr(item, "duration_min", 0) or 0)
            if slow and walk_km > 4.5:
                hits.append(f"J{num} D{day.day} [profile_walk] {walk_km:.2f} km")
            if free_min > 90:
                hits.append(f"J{num} D{day.day} [free_total] {free_min:.0f} min")
        hits.extend(collect_trip_defects(num=num, plan=plan, payload=payload))

    assert not hits, "Warsaw client-mail defects remain:\n" + "\n".join(hits)
