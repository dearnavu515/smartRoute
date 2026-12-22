import json
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import List, Optional
from ..db.database import get_db
from ..db.models import Stop, Route, Edge, FareRule, Schedule

router = APIRouter(prefix="/api/transit", tags=["transit"])

def _fmt_min(m: Optional[int]) -> Optional[str]:
    if m is None:
        return None
    val = int(m) % 1440
    hh, mm = val // 60, val % 60
    suffix = "AM" if hh < 12 else "PM"
    h12 = hh % 12 or 12
    return f"{h12:02d}:{mm:02d} {suffix}"

@router.get("/stops")
def get_stops(mode: Optional[str] = Query(None), db: Session = Depends(get_db)):
    query = db.query(Stop)
    if mode:
        query = query.filter(Stop.mode == mode)
    stops = query.all()
    return [s.to_dict() for s in stops]

@router.get("/routes")
def get_routes(db: Session = Depends(get_db)):
    routes = db.query(Route).all()
    return [r.to_dict() for r in routes]

@router.get("/network-graph")
def get_network_graph(
    include_edges: bool = Query(False),
    db: Session = Depends(get_db)
):
    stops = db.query(Stop).all()
    routes = db.query(Route).all()

    edge_list = []
    if include_edges:
        edges = db.query(Edge).all()
        for e in edges:
            geom = []
            if e.geometry:
                try:
                    geom = json.loads(e.geometry)
                except Exception:
                    pass
            edge_list.append({
                "id": e.id,
                "route_id": e.route_id,
                "from_stop_id": e.from_stop_id,
                "to_stop_id": e.to_stop_id,
                "mode": e.mode,
                "distance_km": e.distance_km,
                "duration_min": e.duration_min,
                "fare": e.fare,
                "geometry": geom
            })

    return {
        "stops": [s.to_dict() for s in stops],
        "routes": [r.to_dict() for r in routes],
        "edges": edge_list
    }

@router.get("/analytics")
def get_transit_analytics(db: Session = Depends(get_db)):
    """Returns live database statistics, per-mode coverage, fare ranges, and route operating windows."""
    stops = db.query(Stop).all()
    routes = db.query(Route).all()
    edges = db.query(Edge).all()
    fare_rules_total = db.query(func.count(FareRule.id)).scalar() or 0
    schedules_total = db.query(func.count(Schedule.id)).scalar() or 0

    stop_by_mode = {}
    for s in stops:
        stop_by_mode[s.mode] = stop_by_mode.get(s.mode, 0) + 1

    route_by_mode = {}
    for r in routes:
        route_by_mode[r.mode] = route_by_mode.get(r.mode, 0) + 1

    edge_by_mode = {}
    for e in edges:
        edge_by_mode[e.mode] = edge_by_mode.get(e.mode, 0) + 1

    sched_by_mode = dict(
        db.query(Schedule.mode, func.count(Schedule.id)).group_by(Schedule.mode).all()
    )
    sched_route_stats = {
        rid: (cnt, min_m, max_m)
        for rid, cnt, min_m, max_m in db.query(
            Schedule.route_id,
            func.count(Schedule.id),
            func.min(Schedule.departure_min),
            func.max(Schedule.departure_min),
        ).group_by(Schedule.route_id).all()
    }
    fare_stats_by_mode = {
        m: (float(mn), float(mx), cnt)
        for m, mn, mx, cnt in db.query(
            FareRule.mode,
            func.min(FareRule.fare),
            func.max(FareRule.fare),
            func.count(FareRule.id),
        ).group_by(FareRule.mode).all()
    }

    mode_meta = [
        ("metro", "Kochi Metro (KMRL)", "#2563eb"),
        ("water_metro", "Water Metro (KWML)", "#0d9488"),
        ("bus", "Feeder Buses", "#ea580c"),
    ]
    modes_summary = []
    for m_key, label, color in mode_meta:
        f_min, f_max, f_cnt = fare_stats_by_mode.get(m_key, (None, None, 0))
        modes_summary.append({
            "mode": m_key,
            "label": label,
            "color": color,
            "stops": stop_by_mode.get(m_key, 0),
            "routes": route_by_mode.get(m_key, 0),
            "edges": edge_by_mode.get(m_key, 0),
            "schedules": sched_by_mode.get(m_key, 0),
            "fare_rules": f_cnt,
            "min_fare": f_min,
            "max_fare": f_max,
        })

    route_summaries = []
    for r in routes:
        cnt, min_m, max_m = sched_route_stats.get(r.id, (0, None, None))
        route_summaries.append({
            "id": r.id,
            "short_name": r.short_name,
            "long_name": r.long_name,
            "mode": r.mode,
            "agency": r.agency,
            "color": r.color,
            "schedules_count": cnt,
            "first_departure": _fmt_min(min_m),
            "last_departure": _fmt_min(max_m),
        })

    return {
        "counts": {
            "stops_total": len(stops),
            "routes_total": len(routes),
            "edges_total": len(edges),
            "walk_interchanges": edge_by_mode.get("walk", 0),
            "fare_rules_total": fare_rules_total,
            "schedules_total": schedules_total,
        },
        "modes": modes_summary,
        "routes": route_summaries,
    }
