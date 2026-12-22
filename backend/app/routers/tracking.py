import asyncio
import math
import time
from typing import Dict, List, Optional, Any
from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy.orm import Session
from ..db.database import get_db, SessionLocal
from ..db.models import Stop, Route, Edge

router = APIRouter(prefix="/api/tracking", tags=["tracking"])

# In-memory cache of route corridors for fast schedule-based vehicle interpolation
_CORRIDORS_CACHE: Optional[Dict[str, Dict[str, Any]]] = None
# In-memory store for real-time GPS pushes (overrides simulated vehicles)
_LIVE_GPS_VEHICLES: Dict[str, Dict[str, Any]] = {}
_GPS_TTL_SEC = 180.0


class VehicleGPSUpdate(BaseModel):
    vehicle_id: str
    route_id: str
    mode: str = "bus"
    lat: float
    lon: float
    speed_kmh: float = 25.0
    bearing: float = 0.0
    next_stop: Optional[str] = None
    eta_min: Optional[float] = None


def _compute_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Computes compass bearing in degrees from point 1 to point 2."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlon)
    return round((math.degrees(math.atan2(y, x)) + 360.0) % 360.0, 1)


def _build_corridors(db: Session) -> Dict[str, Dict[str, Any]]:
    """Builds ordered stop-to-stop segment sequences for every transit route."""
    stops = {s.id: s for s in db.query(Stop).all()}
    routes = {r.id: r for r in db.query(Route).all()}
    edges = db.query(
        Edge.route_id,
        Edge.from_stop_id,
        Edge.to_stop_id,
        Edge.duration_min,
        Edge.distance_km,
    ).filter(Edge.route_id.isnot(None)).all()

    by_route: Dict[str, List[tuple]] = {}
    for rid, u, v, dur, dist in edges:
        if rid in routes and u in stops and v in stops:
            by_route.setdefault(rid, []).append((u, v, max(float(dur or 1.0), 0.5), float(dist or 0.1)))

    corridors: Dict[str, Dict[str, Any]] = {}
    for rid, r_edges in by_route.items():
        route = routes[rid]
        adj: Dict[str, List[tuple]] = {}
        in_deg: Dict[str, int] = {}
        for idx, (u, v, dur, dist) in enumerate(r_edges):
            adj.setdefault(u, []).append((idx, v, dur, dist))
            in_deg[v] = in_deg.get(v, 0) + 1
            in_deg.setdefault(u, 0)

        # Prefer starting at an endpoint stop if one exists
        start_nodes = [u for u in adj if len(adj[u]) > in_deg.get(u, 0)]
        cur = start_nodes[0] if start_nodes else r_edges[0][0]

        used = set()
        ordered_segments = []
        # Walk a clean continuous path along the route
        while len(used) < len(r_edges):
            next_step = None
            for idx, v, dur, dist in adj.get(cur, []):
                if idx not in used:
                    next_step = (idx, cur, v, dur, dist)
                    break
            if not next_step:
                # Jump to any remaining unused edge if route has disconnected branches
                remaining = next(((i, u, v, d, k) for i, (u, v, d, k) in enumerate(r_edges) if i not in used), None)
                if not remaining:
                    break
                next_step = remaining

            idx, u, v, dur, dist = next_step
            used.add(idx)
            s1, s2 = stops[u], stops[v]
            ordered_segments.append({
                "from_name": s1.name,
                "to_name": s2.name,
                "lat1": s1.lat,
                "lon1": s1.lon,
                "lat2": s2.lat,
                "lon2": s2.lon,
                "duration_min": dur,
                "distance_km": dist,
                "bearing": _compute_bearing(s1.lat, s1.lon, s2.lat, s2.lon),
            })
            cur = v

        total_dur = sum(seg["duration_min"] for seg in ordered_segments)
        if ordered_segments and total_dur > 0:
            corridors[rid] = {
                "route_id": rid,
                "route_name": route.short_name,
                "long_name": route.long_name,
                "mode": route.mode,
                "agency": route.agency,
                "color": route.color,
                "total_duration_min": total_dur,
                "segments": ordered_segments,
            }

    return corridors


def _get_corridors(db: Session) -> Dict[str, Dict[str, Any]]:
    global _CORRIDORS_CACHE
    if _CORRIDORS_CACHE is None:
        _CORRIDORS_CACHE = _build_corridors(db)
    return _CORRIDORS_CACHE


def _interpolate_corridor_vehicles(corridors: Dict[str, Dict[str, Any]], route_ids_filter: Optional[List[str]], mode_filter: Optional[str], limit: int) -> List[Dict[str, Any]]:
    now = time.time()
    vehicles: List[Dict[str, Any]] = []

    # Prune stale real GPS pushes and include active ones first
    active_gps_routes = set()
    for vid in list(_LIVE_GPS_VEHICLES.keys()):
        entry = _LIVE_GPS_VEHICLES[vid]
        if now - entry["updated_ts"] > _GPS_TTL_SEC:
            del _LIVE_GPS_VEHICLES[vid]
            continue
        if route_ids_filter and entry["route_id"] not in route_ids_filter:
            continue
        if mode_filter and entry["mode"] != mode_filter:
            continue
        active_gps_routes.add(entry["route_id"])
        vehicles.append({k: v for k, v in entry.items() if k != "updated_ts"})

    # Prioritize core transit corridors first when returning unfiltered "all" view
    priority_order = {"KMRL": 0, "KWML": 1, "FeederBus": 2, "Kochi city boat": 3}
    candidate_corridors = []
    for rid, c in corridors.items():
        if route_ids_filter and rid not in route_ids_filter:
            continue
        if mode_filter and c["mode"] != mode_filter:
            continue
        candidate_corridors.append(c)

    candidate_corridors.sort(key=lambda c: (priority_order.get(c["agency"], 4), c["route_id"]))

    for c in candidate_corridors:
        if len(vehicles) >= limit and not route_ids_filter:
            break
        rid = c["route_id"]
        if rid in active_gps_routes and not route_ids_filter:
            continue

        # Number of vehicles simulated on this route
        if c["agency"] == "KMRL":
            num_vehicles = 4
        elif c["agency"] in ("KWML", "FeederBus"):
            num_vehicles = 2
        else:
            num_vehicles = 1

        total_min = c["total_duration_min"]
        segs = c["segments"]
        route_hash = sum(ord(ch) for ch in rid) % 97

        # Real-time clock minutes (2x gentle demo pace on schedule interpolation so movement is visible smoothly)
        elapsed_base = (now / 60.0) + route_hash * 0.7

        for v_idx in range(num_vehicles):
            if len(vehicles) >= limit and not route_ids_filter:
                break
            pos_min = (elapsed_base + (v_idx * (total_min / num_vehicles))) % total_min
            acc = 0.0
            active_seg = segs[0]
            prog = 0.0
            for seg in segs:
                if acc + seg["duration_min"] >= pos_min:
                    active_seg = seg
                    prog = (pos_min - acc) / seg["duration_min"]
                    break
                acc += seg["duration_min"]

            lat = active_seg["lat1"] + (active_seg["lat2"] - active_seg["lat1"]) * prog
            lon = active_seg["lon1"] + (active_seg["lon2"] - active_seg["lon1"]) * prog
            eta_min = round(max(active_seg["duration_min"] * (1.0 - prog), 0.2), 1)
            speed_kmh = round((active_seg["distance_km"] / max(active_seg["duration_min"] / 60.0, 0.01)), 1)

            vehicles.append({
                "vehicle_id": f"SIM_{rid}_{v_idx + 1}",
                "route_id": rid,
                "route_name": c["route_name"],
                "mode": c["mode"],
                "agency": c["agency"],
                "color": c["color"],
                "lat": round(lat, 6),
                "lon": round(lon, 6),
                "bearing": active_seg["bearing"],
                "speed_kmh": min(max(speed_kmh, 8.0), 65.0),
                "from_stop": active_seg["from_name"],
                "to_stop": active_seg["to_name"],
                "eta_min": eta_min,
                "source": "schedule_sim",
                "updated_at": int(now),
            })

    return vehicles


@router.get("/vehicles")
def get_live_vehicles(
    mode: Optional[str] = Query(None, description="Filter by mode: metro, water_metro, bus"),
    route_ids: Optional[str] = Query(None, description="Comma-separated route IDs to track"),
    limit: int = Query(35, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Returns active live transit vehicle positions (real GPS overrides + schedule interpolation)."""
    corridors = _get_corridors(db)
    rids = [r.strip() for r in route_ids.split(",") if r.strip()] if route_ids else None
    vehicles = _interpolate_corridor_vehicles(corridors, rids, mode, limit)
    return {"count": len(vehicles), "timestamp": int(time.time()), "vehicles": vehicles}


@router.post("/update")
def push_vehicle_gps(payload: VehicleGPSUpdate, db: Session = Depends(get_db)):
    """Ingests real-time GPS coordinates from a driver app, IoT tracker, or GTFS-RT bridge."""
    corridors = _get_corridors(db)
    route_meta = corridors.get(payload.route_id, {})
    now = time.time()

    _LIVE_GPS_VEHICLES[payload.vehicle_id] = {
        "vehicle_id": payload.vehicle_id,
        "route_id": payload.route_id,
        "route_name": route_meta.get("route_name", payload.route_id),
        "mode": payload.mode or route_meta.get("mode", "bus"),
        "agency": route_meta.get("agency", "LiveGPS"),
        "color": route_meta.get("color", "#2563EB"),
        "lat": payload.lat,
        "lon": payload.lon,
        "bearing": payload.bearing,
        "speed_kmh": payload.speed_kmh,
        "from_stop": "En route",
        "to_stop": payload.next_stop or "Next Stop",
        "eta_min": payload.eta_min if payload.eta_min is not None else 2.0,
        "source": "live_gps",
        "updated_at": int(now),
        "updated_ts": now,
    }
    return {"status": "ok", "vehicle_id": payload.vehicle_id}


@router.websocket("/ws")
async def tracking_websocket(
    websocket: WebSocket,
    mode: Optional[str] = None,
    route_ids: Optional[str] = None,
    limit: int = 35,
):
    """Streams live vehicle positions every 2.5 seconds over WebSocket."""
    await websocket.accept()
    rids = [r.strip() for r in route_ids.split(",") if r.strip()] if route_ids else None

    db = SessionLocal()
    try:
        corridors = _get_corridors(db)
    finally:
        db.close()

    try:
        while True:
            vehicles = _interpolate_corridor_vehicles(corridors, rids, mode, limit)
            await websocket.send_json({
                "type": "vehicle_positions",
                "count": len(vehicles),
                "timestamp": int(time.time()),
                "vehicles": vehicles,
            })
            await asyncio.sleep(2.5)
    except WebSocketDisconnect:
        pass
