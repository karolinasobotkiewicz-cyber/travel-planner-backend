"""FIX #360: route defects the client mails that the older gates let through.

The physics checks in `mail_gate_checks` accept a day whose `from` fields all
line up. The client reads the order instead: a visit that happens after the
group already walked away, a car that appears at a POI nobody drove to, a loop
back to a place with nothing in between, and hours of buffer blocks.

Only Kraków / Katowice / Poznań gates use this. Wrocław and Zakopane are not
audited here.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.application.services.plan_service import (
    _fold_place_label, _is_hub_place_label, _place_names_match,
)
from app.domain.models.plan import ItemType
from app.domain.planner.time_utils import time_to_minutes
from app.domain.validators.client_invariants import GENERIC_MEAL, _tv

MEAL_TYPES = (ItemType.LUNCH_BREAK.value, ItemType.DINNER_BREAK.value)
THIN_FREE_MIN = 150
LATE_DINNER_MIN = 20 * 60
MEAL_WAIT_MIN = 40

PREF_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "underground": (
        "guido", "luiza", "sztoln", "podziem", "kopaln", "carboneum",
        "jaskin", "bunkr", "adit", "powstania",
    ),
    "active_sport": (
        "gokart", "wspin", "linow", "cybermagi", "bowling", "skate",
        "jump", "rower", "kajak", "fitnes", "trampolin", "saneczk",
        "grawitacja", "szczesliwick", "szczęśliwick", "park linow",
    ),
    "water_attractions": (
        "term", "aquapark", "park wodny", "jezior", "malta", "basen",
        "plaza", "kapiel", "bulwar", "wisla", "wisły", "wiślan",
    ),
    "local_food_experience": (
        "browar", "muzeum obwarzanka", "rogalowe", "fabryka wodki",
        "pijalnia", "winnic", "czekolad", "serowarn", "targ",
        "wedel", "pierog", "mleczny", "manufaktura cukier", "delicja",
        "wodki", "wódki", "vodka",
    ),
}


def _stop_name(it: Any) -> Optional[str]:
    """Attraction name, or a named restaurant. A generic meal is not a stop."""
    tv = _tv(it)
    if tv == ItemType.ATTRACTION.value:
        nm = (getattr(it, "name", "") or "").strip()
        return nm or None
    if tv in MEAL_TYPES:
        for s in (getattr(it, "suggestions", None) or [])[:1]:
            nm = (
                (s.get("name") or "") if isinstance(s, dict)
                else (getattr(s, "name", "") or "")
            ).strip()
            if nm:
                return nm
        label = (
            getattr(it, "label", None) or getattr(it, "name", None) or ""
        ).strip()
        if label and _fold_place_label(label) not in GENERIC_MEAL:
            return label
    return None


def _clock(it: Any, field: str) -> Optional[int]:
    raw = getattr(it, field, None) or getattr(it, "time", None)
    if not raw:
        return None
    try:
        return time_to_minutes(raw)
    except Exception:
        return None


def _mode(it: Any) -> str:
    return str(
        getattr(getattr(it, "mode", None), "value", getattr(it, "mode", "")) or ""
    ).lower()


def collect_route_defects(
    *,
    num: int,
    day: Any,
    payload: Dict[str, Any],
    city: str,
) -> List[str]:
    hits: List[str] = []
    items = list(day.items or [])
    tag = f"J{num} D{day.day}"
    window = payload.get("daily_time_window") or {}

    def hub(nm: str) -> bool:
        return bool(nm) and (
            _is_hub_place_label(nm) or _place_names_match(nm, city)
        )

    stops = [nm for nm in (_stop_name(it) for it in items) if nm]
    folded_stops = {_fold_place_label(nm) for nm in stops}

    # 1. A visit that happens after the group already left for another stop.
    for idx, it in enumerate(items):
        if _tv(it) != ItemType.ATTRACTION.value:
            continue
        name = (getattr(it, "name", "") or "").strip()
        if not name:
            continue
        inbound = None
        for j in range(idx - 1, -1, -1):
            if _tv(items[j]) != ItemType.TRANSIT.value:
                continue
            if _place_names_match(
                (getattr(items[j], "to_location", "") or ""), name,
            ):
                inbound = j
                break
        if inbound is None:
            continue
        blockers = [
            _stop_name(items[k]) for k in range(inbound + 1, idx)
        ]
        blockers = [
            b for b in blockers if b and not _place_names_match(b, name)
        ]
        if blockers:
            hits.append(
                f"{tag} [visit_after_leaving] {name} zwiedzane po postoju "
                f"{blockers[-1]}"
            )

    # 2. A car that appears at a place nobody drove to.
    car_at: Optional[str] = None
    for it in items:
        if _tv(it) != ItemType.TRANSIT.value:
            continue
        frm = (getattr(it, "from_location", "") or "").strip()
        to = (getattr(it, "to_location", "") or "").strip()
        if "car" not in _mode(it):
            continue
        if not hub(frm) and (car_at is None or not _place_names_match(frm, car_at)):
            hits.append(f"{tag} [ghost_car] auto rusza z '{frm}' bez dojazdu")
        if to:
            car_at = to

    # 3. A loop that leaves a place and comes back with nothing in between,
    #    and a waypoint the plan never actually visits.
    hops = [
        (i, it) for i, it in enumerate(items)
        if _tv(it) == ItemType.TRANSIT.value
    ]
    for pos, (idx, it) in enumerate(hops):
        to = (getattr(it, "to_location", "") or "").strip()
        if not to or hub(to):
            continue
        folded = _fold_place_label(to)
        visited = folded in folded_stops or any(
            len(s) >= 8 and (folded in s or s in folded) for s in folded_stops
        )
        if visited:
            continue
        if pos + 1 < len(hops):
            nxt_idx, nxt = hops[pos + 1]
            nxt_to = (getattr(nxt, "to_location", "") or "").strip()
            frm = (getattr(it, "from_location", "") or "").strip()
            between = [
                _stop_name(items[k]) for k in range(idx + 1, nxt_idx)
            ]
            if not any(between) and nxt_to and _place_names_match(nxt_to, frm):
                hits.append(
                    f"{tag} [loop_no_stop] {frm} → {to} → {frm} bez postoju"
                )
                continue
        hits.append(f"{tag} [waypoint_only] {to} tylko przejazdem")

    # 4. Hours of buffer instead of a plan.
    free_min = 0
    n_attr = 0
    for it in items:
        if _tv(it) == ItemType.FREE_TIME.value:
            try:
                free_min += int(getattr(it, "duration_min", 0) or 0)
            except (TypeError, ValueError):
                pass
        elif _tv(it) == ItemType.ATTRACTION.value:
            n_attr += 1
    if free_min >= THIN_FREE_MIN:
        hits.append(f"{tag} [thin_day] {free_min} min wolnego czasu")
    try:
        win_len = time_to_minutes(window.get("end") or "20:00") - time_to_minutes(
            window.get("start") or "09:00"
        )
    except Exception:
        win_len = 0
    if n_attr <= 1 and win_len >= 6 * 60:
        hits.append(f"{tag} [thin_day] {n_attr} atrakcji w oknie {win_len} min")

    # 5. Meals: the guest must already be there, and not wait for an hour.
    for idx, it in enumerate(items):
        if _tv(it) not in MEAL_TYPES:
            continue
        name = _stop_name(it)
        st = _clock(it, "start_time")
        if not name:
            continue
        prev_stop = None
        for j in range(idx - 1, -1, -1):
            got = _stop_name(items[j])
            if got:
                prev_stop = got
                break
        inbound_end = None
        for j in range(idx - 1, -1, -1):
            if _tv(items[j]) != ItemType.TRANSIT.value:
                continue
            if _place_names_match(
                (getattr(items[j], "to_location", "") or ""), name,
            ):
                inbound_end = _clock(items[j], "end_time")
                break
        here = prev_stop is not None and _place_names_match(prev_stop, name)
        if not here and inbound_end is None:
            hits.append(f"{tag} [meal_no_hop] {name} bez dojścia")
        if inbound_end is not None and st is not None and st - inbound_end >= MEAL_WAIT_MIN:
            hits.append(
                f"{tag} [meal_wait] {st - inbound_end} min czekania na {name}"
            )
        if (
            _tv(it) == ItemType.DINNER_BREAK.value
            and st is not None
            and st >= LATE_DINNER_MIN
        ):
            hits.append(f"{tag} [late_dinner] {getattr(it, 'start_time', '')}")

    return hits


def collect_trip_defects(
    *,
    num: int,
    plan: Any,
    payload: Dict[str, Any],
) -> List[str]:
    """A preference the whole trip never delivers."""
    hits: List[str] = []
    prefs = [str(p).lower() for p in (payload.get("preferences") or [])]
    parts: List[str] = []
    for day in plan.days:
        for it in (day.items or []):
            tv = _tv(it)
            if tv == ItemType.ATTRACTION.value:
                parts.append(_fold_place_label(getattr(it, "name", "") or ""))
            elif tv in MEAL_TYPES:
                # Named restaurants also deliver local_food_experience.
                for s in (getattr(it, "suggestions", None) or [])[:1]:
                    nm = (
                        (s.get("name") or "") if isinstance(s, dict)
                        else (getattr(s, "name", "") or "")
                    )
                    if nm:
                        parts.append(_fold_place_label(nm))
                lab = (
                    getattr(it, "label", None) or getattr(it, "name", None) or ""
                )
                if lab:
                    parts.append(_fold_place_label(lab))
    names = " ".join(parts)
    for key, words in PREF_KEYWORDS.items():
        if key not in prefs:
            continue
        if not any(w in names for w in words):
            hits.append(f"J{num} [pref_missing] {key}")
    return hits


# FIX #368 shapes the Poznań / Katowice / Warsaw gates must fail on.
_KIDS_MARKERS = (
    "pixel", "kleks", "cybermag", "funhouse", "jumpcity", "gokart",
    "trampolin", "legendia", "guliwer", "bajka pana kleksa",
)
_KAT_CLUSTERS = (
    ("park_zoo", (
        "park slaski", "park śląski", "zoo", "etnograficzn",
        "planetarium", "legendia",
    )),
    ("centre", (
        "rynek", "nikiszowiec", "spodek", "muzeum historii",
        "pijalnia", "mhk",
    )),
    ("giszowiec", ("giszowiec",)),
)


def _cluster_of(name: str) -> Optional[str]:
    folded = _fold_place_label(name)
    for key, words in _KAT_CLUSTERS:
        if any(w in folded for w in words):
            return key
    return None


def collect_shape_defects(
    *,
    num: int,
    day: Any,
    payload: Dict[str, Any],
    city: str,
) -> List[str]:
    """Activate FIX #368 mail classes plus Katowice cluster / audience shapes."""
    hits: List[str] = []
    items = list(day.items or [])
    tag = f"J{num} D{day.day}"
    group = str(((payload.get("group") or {}).get("type")) or "").lower()
    kids = "kid" in group or "family" in group or bool(
        (payload.get("group") or {}).get("children_age")
    )
    couple = any(k in group for k in ("couple", "friends", "para", "znajom"))
    city_fold = _fold_place_label(city)

    def hub(nm: str) -> bool:
        return bool(nm) and (
            _is_hub_place_label(nm) or _place_names_match(nm, city)
        )

    # generic_hub: bare city pin mid-day (not first/last hop).
    hops = [
        (i, it) for i, it in enumerate(items)
        if _tv(it) == ItemType.TRANSIT.value
    ]
    for pos, (idx, it) in enumerate(hops):
        frm = (getattr(it, "from_location", "") or "").strip()
        to = (getattr(it, "to_location", "") or "").strip()
        if not (hub(frm) or hub(to)):
            continue
        if pos == 0 or pos == len(hops) - 1:
            continue
        try:
            km = float(getattr(it, "distance_km", 0) or 0)
        except (TypeError, ValueError):
            km = 0.0
        if km <= 3.0 or hub(to) and city_fold and _fold_place_label(to) in (
            city_fold, city_fold + " centrum",
        ):
            hits.append(f"{tag} [generic_hub] {frm} → {to}")

    # aba_visit_after_leave / aba_return_loop / transit_without_visit
    for pos, (idx, it) in enumerate(hops):
        to = (getattr(it, "to_location", "") or "").strip()
        frm = (getattr(it, "from_location", "") or "").strip()
        if not to or hub(to):
            continue
        visited_here = False
        left_without = False
        if pos + 1 < len(hops):
            nxt_idx, nxt = hops[pos + 1]
            between = items[idx + 1:nxt_idx]
            for mid in between:
                if _stop_name(mid) and _place_names_match(_stop_name(mid) or "", to):
                    visited_here = True
            nxt_to = (getattr(nxt, "to_location", "") or "").strip()
            nxt_frm = (getattr(nxt, "from_location", "") or "").strip()
            if (
                not visited_here
                and nxt_frm
                and _place_names_match(nxt_frm, to)
            ):
                left_without = True
                hits.append(f"{tag} [transit_without_visit] {to}")
                if nxt_to and _place_names_match(nxt_to, frm):
                    hits.append(f"{tag} [aba_return_loop] {frm} → {to} → {frm}")
        # Visit that resumes after the group already left for another stop.
        for j in range(idx + 1, len(items)):
            if _tv(items[j]) != ItemType.ATTRACTION.value:
                continue
            nm = (getattr(items[j], "name", "") or "").strip()
            if not nm or not _place_names_match(nm, to):
                continue
            blockers = [
                _stop_name(items[k]) for k in range(idx + 1, j)
            ]
            blockers = [
                b for b in blockers if b and not _place_names_match(b, nm)
            ]
            if blockers:
                hits.append(
                    f"{tag} [aba_visit_after_leave] {nm} po {blockers[-1]}"
                )
            break
        _ = left_without

    # district_ping_pong / cluster_ping_pong
    cluster_seq: List[str] = []
    for it in items:
        nm = _stop_name(it)
        if not nm:
            continue
        cl = _cluster_of(nm)
        if cl and (not cluster_seq or cluster_seq[-1] != cl):
            cluster_seq.append(cl)
    if len(cluster_seq) >= 3:
        for i in range(len(cluster_seq) - 2):
            if cluster_seq[i] == cluster_seq[i + 2] and cluster_seq[i] != cluster_seq[i + 1]:
                hits.append(
                    f"{tag} [district_ping_pong] "
                    f"{cluster_seq[i]}→{cluster_seq[i+1]}→{cluster_seq[i+2]}"
                )
                hits.append(
                    f"{tag} [cluster_ping_pong] "
                    f"{cluster_seq[i]}→{cluster_seq[i+1]}→{cluster_seq[i+2]}"
                )

    # stacked_free_time
    run = 0
    for it in items:
        if _tv(it) == ItemType.FREE_TIME.value:
            run += 1
            if run >= 2:
                hits.append(f"{tag} [stacked_free_time]")
                break
        else:
            run = 0

    # stale_leg_distance: labelled km far under/over haversine when both pins exist
    try:
        from app.infrastructure.routing.haversine import haversine_km
    except Exception:
        haversine_km = None  # type: ignore
    if haversine_km is not None:
        pts: Dict[str, Tuple[float, float]] = {}
        for it in items:
            nm = _stop_name(it) or (getattr(it, "name", "") or "")
            lat, lng = getattr(it, "lat", None), getattr(it, "lng", None)
            if nm and lat not in (None, 0, 0.0) and lng not in (None, 0, 0.0):
                try:
                    pts[_fold_place_label(nm)] = (float(lat), float(lng))
                except (TypeError, ValueError):
                    pass
        for _, it in hops:
            frm = (getattr(it, "from_location", "") or "").strip()
            to = (getattr(it, "to_location", "") or "").strip()
            a = pts.get(_fold_place_label(frm))
            b = pts.get(_fold_place_label(to))
            if not a or not b:
                continue
            try:
                claimed = float(getattr(it, "distance_km", 0) or 0)
                real = float(haversine_km(a[0], a[1], b[0], b[1]))
            except Exception:
                continue
            if claimed <= 0 or real < 0.3:
                continue
            if claimed < real * 0.5 - 0.3 or claimed > real * 2.5 + 0.5:
                hits.append(
                    f"{tag} [stale_leg_distance] {frm}→{to} "
                    f"claimed={claimed:.2f} real={real:.2f}"
                )

    # missing_cost_estimate
    for it in items:
        if _tv(it) != ItemType.ATTRACTION.value:
            continue
        try:
            cost = int(getattr(it, "cost_estimate", 0) or 0)
        except (TypeError, ValueError):
            cost = 0
        ticket = getattr(it, "ticket", None)
        paid = False
        if ticket is not None:
            try:
                paid = bool(getattr(ticket, "normal", None) or getattr(ticket, "price", None))
            except Exception:
                paid = False
        if paid and cost <= 0:
            hits.append(
                f"{tag} [missing_cost_estimate] {getattr(it, 'name', '')}"
            )

    # meal_only_drive: long car hop that only serves a meal then leaves
    for pos, (idx, it) in enumerate(hops):
        if "car" not in _mode(it):
            continue
        try:
            km = float(getattr(it, "distance_km", 0) or 0)
        except (TypeError, ValueError):
            km = 0.0
        if km < 8:
            continue
        to = (getattr(it, "to_location", "") or "").strip()
        if not to or hub(to):
            continue
        if pos + 1 >= len(hops):
            continue
        nxt_idx, nxt = hops[pos + 1]
        between = items[idx + 1:nxt_idx]
        meals = [x for x in between if _tv(x) in MEAL_TYPES]
        attrs = [x for x in between if _tv(x) == ItemType.ATTRACTION.value]
        if meals and not attrs:
            hits.append(f"{tag} [meal_only_drive] {km:.1f} km → {to}")

    # audience_mismatch
    for it in items:
        if _tv(it) != ItemType.ATTRACTION.value:
            continue
        nm = (getattr(it, "name", "") or "").strip()
        folded = _fold_place_label(nm)
        if couple and not kids and any(k in folded for k in _KIDS_MARKERS):
            hits.append(f"{tag} [audience_mismatch] kids POI for adults: {nm}")

    # free_total
    free_min = 0
    for it in items:
        if _tv(it) == ItemType.FREE_TIME.value:
            try:
                free_min += int(getattr(it, "duration_min", 0) or 0)
            except (TypeError, ValueError):
                pass
    if free_min > 90:
        hits.append(f"{tag} [free_total] {free_min} min")

    return hits


def collect_mail_wave_hits(
    *,
    num: int,
    day: Any,
    payload: Dict[str, Any],
    city: str,
) -> List[str]:
    """Shapes from the twelve-city mail that the older gates did not name."""
    hits: List[str] = []
    items = list(day.items or [])
    tag = f"J{num} D{day.day}"
    group = str(((payload.get("group") or {}).get("type")) or "").lower()
    kids = "kid" in group or "family" in group or bool(
        (payload.get("group") or {}).get("children_age")
    )
    window = payload.get("daily_time_window") or {}
    try:
        win_start = time_to_minutes(window.get("start") or "09:00")
        win_end = time_to_minutes(window.get("end") or "20:00")
    except Exception:
        win_start, win_end = 9 * 60, 20 * 60
    lunch_en = dinner_st = None
    n_attr = 0
    seen_coord: List[Tuple[str, float, float]] = []
    for idx, it in enumerate(items):
        tv = _tv(it)
        if tv == ItemType.ATTRACTION.value:
            n_attr += 1
            nm = (getattr(it, "name", "") or "").strip()
            folded = _fold_place_label(nm)
            if not kids and any(k in folded for k in _KIDS_MARKERS):
                hits.append(f"{tag} [audience_mismatch] {nm}")
            if "spodek" in folded:
                st, en = _clock(it, "start_time"), _clock(it, "end_time")
                if st is not None and en is not None and en - st > 45:
                    hits.append(f"{tag} [overlong_spodek] {en - st} min")
            lat, lng = getattr(it, "lat", None), getattr(it, "lng", None)
            try:
                if lat not in (None, 0, 0.0) and lng not in (None, 0, 0.0):
                    plat, plng = float(lat), float(lng)
                    for prev_nm, a, b in seen_coord:
                        from app.infrastructure.routing.haversine import haversine_km
                        if haversine_km(plat, plng, a, b) < 0.03 and prev_nm != folded:
                            hits.append(
                                f"{tag} [duplicate_pin] {prev_nm} ~ {folded}"
                            )
                            break
                    seen_coord.append((folded, plat, plng))
            except (TypeError, ValueError):
                pass
        elif tv == ItemType.LUNCH_BREAK.value:
            lunch_en = _clock(it, "end_time")
            st = _clock(it, "start_time")
            if st is not None and st >= 15 * 60 + 30:
                hits.append(f"{tag} [late_lunch] {getattr(it, 'start_time', '')}")
        elif tv == ItemType.DINNER_BREAK.value:
            dinner_st = _clock(it, "start_time")
            if dinner_st is not None and dinner_st >= 21 * 60:
                hits.append(f"{tag} [late_dinner] {getattr(it, 'start_time', '')}")
        elif tv == ItemType.FREE_TIME.value:
            label = (getattr(it, "label", "") or "").lower()
            st = _clock(it, "start_time")
            if "kolacji" in label and (dinner_st is None or (st is not None and dinner_st is not None and st < dinner_st) or dinner_st is None):
                if "kolacji" in label and (dinner_st is None or (st is not None and st < (dinner_st or 24 * 60))):
                    if dinner_st is None or (st is not None and st < dinner_st):
                        hits.append(f"{tag} [ft_before_dinner] {getattr(it, 'start_time', '')}")
        elif tv == ItemType.TRANSIT.value:
            mode = _mode(it)
            frm = (getattr(it, "from_location", "") or "").strip()
            to = (getattr(it, "to_location", "") or "").strip()
            try:
                km = float(getattr(it, "distance_km", 0) or 0)
            except (TypeError, ValueError):
                km = 0.0
            mins = int(getattr(it, "duration_min", 0) or 0)
            first_hop = not any(
                _tv(items[j]) == ItemType.TRANSIT.value for j in range(idx)
            )
            if "walk" in mode and km >= 0.8 and mins > 0 and (km / mins) * 60 > 8:
                hits.append(f"{tag} [fast_walk] {km:.2f} km / {mins} min {frm} → {to}")
            if "walk" in mode and km >= 8:
                hits.append(f"{tag} [long_walk] {km:.1f} km {frm} → {to}")
            if mins <= 0 and km >= 0.3:
                hits.append(f"{tag} [zero_hop] {frm} → {to}")
            if "car" in mode and km >= 25 and mins >= 20 and not first_hop:
                nxt = next((
                    items[j] for j in range(idx + 1, len(items))
                    if _tv(items[j]) == ItemType.ATTRACTION.value
                ), None)
                dur = 0
                if nxt is not None:
                    st, en = _clock(nxt, "start_time"), _clock(nxt, "end_time")
                    dur = (en - st) if st is not None and en is not None else 0
                if nxt is not None and dur < mins:
                    hits.append(f"{tag} [far_short] {km:.1f} km / {mins} min → {getattr(nxt, 'name', to)}")
            bare = _place_names_match(to, city) or _place_names_match(frm, city)
            if bare and not first_hop and km >= 0.4 and (
                _fold_place_label(to) in (_fold_place_label(city),) or
                _fold_place_label(frm) in (_fold_place_label(city),)
            ):
                hits.append(f"{tag} [generic_hub] {frm} → {to}")
    if win_end >= 18 * 60 and n_attr >= 1 and dinner_st is None:
        hits.append(f"{tag} [no_dinner]")
    if win_end - win_start >= 5 * 60 and n_attr >= 1 and lunch_en is None and not any(
        _tv(it) == ItemType.LUNCH_BREAK.value for it in items
    ):
        hits.append(f"{tag} [no_lunch]")
    if lunch_en is not None and dinner_st is not None and dinner_st - lunch_en > 6 * 60:
        between = False
        for it in items:
            if _tv(it) != ItemType.ATTRACTION.value:
                continue
            st = _clock(it, "start_time")
            if st is not None and lunch_en <= st < dinner_st:
                between = True
                break
        if not between:
            hits.append(f"{tag} [meal_span] {dinner_st - lunch_en} min")
    return hits
