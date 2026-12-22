import json
import math
import heapq
from bisect import bisect_left
from datetime import datetime
from typing import Dict, List, Any, Optional
from sqlalchemy.orm import Session
from ..db.models import Stop, Route, Edge, FareRule, Schedule

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculates the Great Circle distance in kilometers between two geographic coordinates."""
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

class MultimodalRouter:
    """
    Multimodal Dijkstra Routing Engine.
    Combines Metro, Water Metro, and Feeder Buses into a unified graph.
    """
    def __init__(self, db: Session):
        self.db = db
        self.stops = {s.id: s for s in db.query(Stop).all()}
        self.routes = {r.id: r for r in db.query(Route).all()}
        self.fare_rules = self._load_fare_rules()
        self.schedules, self.route_schedules = self._load_schedules()
        self.graph = self._build_graph()

    def _load_schedules(self) -> tuple:
        """Loads sorted departure minutes per (route_id, stop_id) and per route_id."""
        by_stop: Dict[tuple, List[int]] = {}
        by_route_set: Dict[str, set] = {}
        for row in self.db.query(Schedule).all():
            by_stop.setdefault((row.route_id, row.stop_id), []).append(row.departure_min)
            by_route_set.setdefault(row.route_id, set()).add(row.departure_min)
        for key in by_stop:
            by_stop[key] = sorted(set(by_stop[key]))
        by_route = {rid: sorted(vals) for rid, vals in by_route_set.items()}
        return by_stop, by_route

    def _parse_departure_time(self, departure_time: Optional[str]) -> int:
        """Parses 'HH:MM' into minutes since midnight; defaults to current local time."""
        if departure_time:
            try:
                parts = departure_time.strip().split(":")
                hh, mm = int(parts[0]), int(parts[1])
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    return hh * 60 + mm
            except Exception:
                pass
        now = datetime.now()
        return now.hour * 60 + now.minute

    def _fmt_clock(self, total_min: float) -> str:
        """Formats minutes since midnight as 'HH:MM AM/PM'."""
        m = int(round(total_min)) % 1440
        hh = m // 60
        mm = m % 60
        suffix = "AM" if hh < 12 else "PM"
        h12 = hh % 12 or 12
        return f"{h12:02d}:{mm:02d} {suffix}"

    def _next_departure(
        self,
        route_id: Optional[str],
        stop_id: str,
        mode: str,
        current_min: float
    ) -> tuple:
        """Finds next scheduled departure >= current_min, returning (dep_min, wait_min, is_next_day, source)."""
        if mode == "walk":
            return current_min, 0, False, "Walk immediately"

        times = self.schedules.get((route_id, stop_id)) if route_id else None
        source = "Stop timetable"
        if not times and route_id:
            times = self.route_schedules.get(route_id)
            source = "Route timetable"

        if times:
            day_offset = int(current_min // 1440) * 1440
            cur_in_day = int(math.ceil(current_min)) - day_offset
            idx = bisect_left(times, cur_in_day)
            if idx < len(times):
                dep_abs = day_offset + times[idx]
                is_next_day = False
            else:
                dep_abs = day_offset + 1440 + times[0]
                is_next_day = True
            wait_min = max(0, int(round(dep_abs - current_min)))
            return float(dep_abs), wait_min, is_next_day, source

        default_headway = {"metro": 8, "water_metro": 15, "bus": 20}.get(mode, 15)
        wait_min = min(5, default_headway // 3)
        return current_min + wait_min, wait_min, False, f"Estimated (~{default_headway}m headway)"

    def _apply_schedule(self, itinerary: Dict[str, Any], start_min: int) -> Dict[str, Any]:
        """Annotates every leg and itinerary summary with real departure/arrival times and wait times."""
        if not itinerary:
            return itinerary

        legs = itinerary.get("legs", [])
        if not legs:
            clock = self._fmt_clock(start_min)
            itinerary["requested_departure_time"] = clock
            itinerary["departure_time"] = clock
            itinerary["arrival_time"] = clock
            itinerary["total_wait_min"] = 0
            itinerary["total_journey_min"] = 0.0
            return itinerary

        cursor = float(start_min)
        total_wait = 0
        first_dep = None
        base_day = int(start_min // 1440) * 1440

        for leg in legs:
            mode = leg.get("mode", "walk")
            dur = float(leg.get("duration_min", 0.0))
            if mode == "walk":
                dep = cursor
                arr = dep + dur
                leg["wait_min"] = 0
                leg["departure_time"] = self._fmt_clock(dep) + (" (+1d)" if dep >= base_day + 1440 else "")
                leg["arrival_time"] = self._fmt_clock(arr) + (" (+1d)" if arr >= base_day + 1440 else "")
                leg["schedule_note"] = "Walk immediately"
            else:
                from_id = leg.get("from_stop", {}).get("id", "")
                dep, wait_min, is_next_day, src = self._next_departure(leg.get("route_id"), from_id, mode, cursor)
                arr = dep + dur
                total_wait += wait_min
                leg["wait_min"] = wait_min
                leg["departure_time"] = self._fmt_clock(dep) + (" (+1d)" if dep >= base_day + 1440 else "")
                leg["arrival_time"] = self._fmt_clock(arr) + (" (+1d)" if arr >= base_day + 1440 else "")
                leg["schedule_note"] = f"{src} • Next day service" if is_next_day else src

            if first_dep is None:
                first_dep = dep
            cursor = arr

        first_dep_val = first_dep if first_dep is not None else start_min
        itinerary["requested_departure_time"] = self._fmt_clock(start_min)
        itinerary["departure_time"] = self._fmt_clock(first_dep_val) + (" (+1d)" if first_dep_val >= base_day + 1440 else "")
        itinerary["arrival_time"] = self._fmt_clock(cursor) + (" (+1d)" if cursor >= base_day + 1440 else "")
        itinerary["total_wait_min"] = int(total_wait)
        itinerary["total_journey_min"] = round(cursor - start_min, 1)
        return itinerary

    def _load_fare_rules(self) -> Dict[tuple, float]:
        """Loads official station-to-station fare rules into an O(1) lookup dictionary."""
        rules: Dict[tuple, float] = {}
        for r in self.db.query(FareRule).all():
            rules[(r.mode, r.origin_id, r.destination_id)] = float(r.fare)
        return rules

    def _compute_leg_fare(
        self,
        mode: str,
        route_id: Optional[str],
        from_stop_id: str,
        to_stop_id: str,
        dist_km: float,
        edge_fare_sum: float
    ) -> float:
        """Resolves official ticket fare for a transit leg using FareRule table and mode slabs."""
        if mode == "walk":
            return 0.0

        exact = (
            self.fare_rules.get((mode, from_stop_id, to_stop_id))
            or self.fare_rules.get((mode, to_stop_id, from_stop_id))
        )
        if exact is not None:
            return exact

        if mode == "metro":
            if dist_km <= 2.0:
                return 10.0
            if dist_km <= 5.0:
                return 20.0
            if dist_km <= 10.0:
                return 30.0
            if dist_km <= 15.0:
                return 40.0
            if dist_km <= 20.0:
                return 50.0
            return 60.0

        if mode == "water_metro":
            if dist_km <= 2.5:
                return 20.0
            if dist_km <= 5.5:
                return 30.0
            return 40.0

        if mode == "bus":
            # MG Road & Kadavanthra circles operate at Rs. 20 flat ticket from anywhere
            if route_id in ("BUS_R3", "BUS_R5"):
                return 20.0
            if dist_km <= 4.0:
                return 20.0
            if dist_km <= 8.0:
                return 25.0
            if dist_km <= 12.0:
                return 30.0
            if dist_km <= 16.0:
                return 35.0
            return 40.0

        return round(edge_fare_sum, 2)

    def _build_graph(self) -> Dict[str, List[Dict[str, Any]]]:
        """Builds a lightweight adjacency list graph mapping stop_id -> outgoing edges."""
        adj: Dict[str, List[Dict[str, Any]]] = {sid: [] for sid in self.stops}
        # Query only numeric/ID columns so loading 45k+ edges stays sub-second
        edges = self.db.query(
            Edge.from_stop_id,
            Edge.to_stop_id,
            Edge.mode,
            Edge.route_id,
            Edge.duration_min,
            Edge.distance_km,
            Edge.fare,
        ).all()
        for from_id, to_id, mode, route_id, dur, dist, fare in edges:
            if from_id in adj and to_id in self.stops:
                adj[from_id].append({
                    "to": to_id,
                    "mode": mode,
                    "route_id": route_id,
                    "duration": dur,
                    "distance": dist,
                    "fare": fare,
                })
        return adj

    def find_shortest_path(
        self,
        origin_id: str,
        destination_id: str,
        preference: str = "fastest",
        allowed_modes: Optional[set] = None,
        boost_mode: Optional[str] = None,
        departure_time: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Executes Dijkstra's algorithm to find the optimal multimodal path.
        Applies mode switch penalties and dynamic weight optimization based on user preference.
        """
        if origin_id not in self.stops or destination_id not in self.stops:
            return None

        start_min = self._parse_departure_time(departure_time)

        if origin_id == destination_id:
            s = self.stops[origin_id]
            return self._apply_schedule({
                "origin": s.to_dict(),
                "destination": s.to_dict(),
                "total_duration_min": 0,
                "total_distance_km": 0,
                "total_fare": 0,
                "legs": [],
                "summary": "Origin and destination are the same station."
            }, start_min)

        # Min-Priority Queue stores tuples of:
        # (accumulated_cost, counter, current_stop_id, last_mode, last_route_id, path_edges)
        best_cost: Dict[str, float] = {}
        count = 0
        pq = [(0.0, count, origin_id, None, None, [])]

        transfer_penalty = 4.0 if preference == "least_transfers" else 2.5

        while pq:
            cost, _, u, last_mode, last_route_id, path = heapq.heappop(pq)

            if u == destination_id:
                return self._format_itinerary(origin_id, destination_id, path, start_min=start_min)

            if u in best_cost and best_cost[u] <= cost:
                continue
            best_cost[u] = cost

            for edge in self.graph.get(u, []):
                v = edge["to"]
                edge_mode = edge["mode"]
                if allowed_modes and edge_mode not in allowed_modes:
                    continue
                edge_route = edge["route_id"]

                is_mode_switch = bool(
                    last_mode and edge_mode != last_mode and edge_mode != "walk" and last_mode != "walk"
                )
                is_route_switch = bool(
                    last_route_id and edge_route and edge_route != last_route_id and edge_mode != "walk"
                )

                # Calculate edge weight based on user optimization preference or boosted mode
                if boost_mode:
                    if edge_mode == boost_mode:
                        edge_weight = max(edge["duration"] * 0.35, 0.2)
                    elif edge_mode == "walk":
                        edge_weight = edge["duration"]
                    else:
                        edge_weight = edge["duration"] * 2.5
                    if is_mode_switch or is_route_switch:
                        edge_weight += 1.5
                elif preference == "cheapest":
                    edge_weight = edge["fare"] + (edge["duration"] * 0.1)
                    if is_route_switch:
                        edge_weight += 1.0
                elif preference == "greenest":
                    eco_penalty = {"walk": 0.0, "water_metro": 0.5, "city_boat": 0.7, "metro": 1.0, "bus": 3.0}
                    edge_weight = edge["duration"] + (eco_penalty.get(edge_mode, 2.0) * edge["distance"])
                    if is_mode_switch or is_route_switch:
                        edge_weight += 1.5
                else:  # fastest / least_transfers
                    edge_weight = edge["duration"]
                    # Add mode/route transfer penalty when switching transit lines
                    if is_mode_switch or is_route_switch:
                        edge_weight += transfer_penalty

                new_cost = cost + edge_weight
                if v not in best_cost or new_cost < best_cost[v]:
                    count += 1
                    next_route = edge_route if edge_mode != "walk" else last_route_id
                    heapq.heappush(pq, (new_cost, count, v, edge_mode, next_route, path + [edge | {"from": u}]))

        return None

    def find_all_routes(
        self,
        origin_id: str,
        destination_id: str,
        preference: str = "fastest",
        departure_time: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Calculates distinct route options across preferences and all available transit modes."""
        if origin_id not in self.stops or destination_id not in self.stops:
            return []

        options = []
        seen_keys = set()

        core_prefs = [
            ("fastest", "Fastest Route", "Direct & fastest travel time", None, None),
            ("cheapest", "Cheapest Route", "Lowest total fare cost", None, None),
            ("greenest", "Greenest Eco Route", "Minimizes carbon footprint", None, None),
            ("least_transfers", "Minimum Transfers Route", "Minimizes mode switches", None, None),
        ]
        # Put user's selected preference first
        core_prefs.sort(key=lambda p: 0 if p[0] == preference else 1)

        mode_variants = [
            ("bus_only", "Bus-Only Route", "All-bus route without rail or ferry", {"bus", "walk"}, None),
            ("metro_priority", "Metro Priority Route", "Uses Kochi Metro rail corridor", None, "metro"),
            ("water_metro_priority", "Water Metro Route", "Uses Kochi Water Metro ferry", None, "water_metro"),
            ("city_boat_priority", "City Boat / Ferry Route", "Uses Kochi City Boat waterways", None, "city_boat"),
        ]

        for pref_code, title, desc, allowed_m, boost_m in core_prefs + mode_variants:
            itinerary = self.find_shortest_path(
                origin_id,
                destination_id,
                preference=pref_code if pref_code in ("fastest", "cheapest", "greenest", "least_transfers") else "fastest",
                allowed_modes=allowed_m,
                boost_mode=boost_m,
                departure_time=departure_time,
            )
            if itinerary and itinerary.get("legs"):
                if boost_m and boost_m not in itinerary.get("modes", []):
                    continue
                path_key = tuple(
                    (leg["mode"], leg.get("route_id"), leg["from_stop"]["id"], leg["to_stop"]["id"])
                    for leg in itinerary["legs"]
                )
                if path_key not in seen_keys:
                    seen_keys.add(path_key)
                    itinerary["option_id"] = len(options) + 1
                    itinerary["title"] = f"Option {len(options) + 1}: {title}"
                    itinerary["description"] = desc
                    itinerary["preference_type"] = pref_code
                    options.append(itinerary)

        return options

    def find_nearest_stops(self, lat: float, lon: float, limit: int = 4) -> List[Stop]:
        """Returns up to `limit` nearest transit stops sorted by Haversine distance."""
        ranked = sorted(
            self.stops.values(),
            key=lambda s: haversine_km(lat, lon, s.lat, s.lon)
        )
        return ranked[:limit]

    def find_nearest_stop(self, lat: float, lon: float) -> Optional[Stop]:
        """Finds the nearest transit stop to a given (lat, lon) coordinate using Haversine distance."""
        stops = self.find_nearest_stops(lat, lon, limit=1)
        return stops[0] if stops else None

    def find_all_routes_for_points(
        self,
        origin_id: Optional[str] = None,
        destination_id: Optional[str] = None,
        origin_lat: Optional[float] = None,
        origin_lon: Optional[float] = None,
        origin_name: Optional[str] = None,
        dest_lat: Optional[float] = None,
        dest_lon: Optional[float] = None,
        dest_name: Optional[str] = None,
        preference: str = "fastest",
        departure_time: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Handles route calculation between station IDs or arbitrary map click coordinates."""
        start_min = self._parse_departure_time(departure_time)
        start_candidates = []
        custom_origin = None
        orig_lat, orig_lon = origin_lat, origin_lon
        orig_label = origin_name or "Start Location"

        if origin_lat is not None and origin_lon is not None:
            near_stops = self.find_nearest_stops(origin_lat, origin_lon, limit=4)
            start_candidates = [s.id for s in near_stops]
            if start_candidates:
                custom_origin = {"id": "START_POINT", "name": orig_label, "lat": origin_lat, "lon": origin_lon, "mode": "walk"}
        elif origin_id in self.stops:
            s = self.stops[origin_id]
            start_candidates = [origin_id]
            orig_lat, orig_lon, orig_label = s.lat, s.lon, s.name

        target_candidates = []
        custom_dest = None
        dest_l_lat, dest_l_lon = dest_lat, dest_lon
        dest_label = dest_name or "Destination Location"

        if dest_lat is not None and dest_lon is not None:
            near_stops = self.find_nearest_stops(dest_lat, dest_lon, limit=4)
            target_candidates = [s.id for s in near_stops]
            if target_candidates:
                custom_dest = {"id": "DEST_POINT", "name": dest_label, "lat": dest_lat, "lon": dest_lon, "mode": "walk"}
        elif destination_id in self.stops:
            s = self.stops[destination_id]
            target_candidates = [destination_id]
            dest_l_lat, dest_l_lon, dest_label = s.lat, s.lon, s.name

        # Calculate primary transit options, falling back to nearby stops if closest is one-way/disconnected
        options = []
        for s_id in start_candidates:
            for t_id in target_candidates:
                options = self.find_all_routes(s_id, t_id, preference=preference, departure_time=departure_time)
                if options:
                    break
            if options:
                break

        # Enhance options by attaching walk legs if custom start/end points exist
        enhanced = []
        for opt in options:
            enhanced.append(self._attach_custom_endpoints(dict(opt), custom_origin, custom_dest, start_min=start_min))

        # Check for direct walking option if distance is short
        if orig_lat and orig_lon and dest_l_lat and dest_l_lon:
            direct_dist = haversine_km(orig_lat, orig_lon, dest_l_lat, dest_l_lon)
            if direct_dist <= 1.5 or not enhanced:
                walk_dur = round((direct_dist / 4.5) * 60, 1)
                orig_info = custom_origin or (self.stops[origin_id].to_dict() if origin_id in self.stops else {"id": "START", "name": orig_label, "lat": orig_lat, "lon": orig_lon, "mode": "walk"})
                dest_info = custom_dest or (self.stops[destination_id].to_dict() if destination_id in self.stops else {"id": "DEST", "name": dest_label, "lat": dest_l_lat, "lon": dest_l_lon, "mode": "walk"})
                walk_opt = {
                    "origin": orig_info,
                    "destination": dest_info,
                    "total_duration_min": walk_dur,
                    "total_distance_km": round(direct_dist, 2),
                    "total_fare": 0.0,
                    "modes": ["walk"],
                    "transfer_count": 0,
                    "legs": [{
                        "step": 1,
                        "from_stop": orig_info,
                        "to_stop": dest_info,
                        "mode": "walk",
                        "route_name": "Direct Walk",
                        "duration_min": walk_dur,
                        "distance_km": round(direct_dist, 2),
                        "fare": 0.0,
                        "intermediate_stops_count": 0,
                        "instruction": f"Direct walk {round(direct_dist, 2)}km from {orig_label} to {dest_label}",
                        "geometry": [[orig_lat, orig_lon], [dest_l_lat, dest_l_lon]]
                    }],
                    "route_polyline": [[orig_lat, orig_lon], [dest_l_lat, dest_l_lon]],
                    "title": "Option 1: Direct Walk",
                    "description": "Short walking distance (No transit required)",
                    "preference_type": "walk"
                }
                enhanced.insert(0, self._apply_schedule(walk_opt, start_min))

        for idx, opt in enumerate(enhanced):
            opt["option_id"] = idx + 1
            raw_title = opt.get("title", "Alternative Route")
            if "Option" in raw_title:
                raw_title = raw_title.split(":", 1)[-1].strip()
            opt["title"] = f"Option {idx + 1}: {raw_title}"

        return enhanced

    def _attach_custom_endpoints(
        self,
        itinerary: Dict[str, Any],
        custom_origin: Optional[Dict[str, Any]],
        custom_dest: Optional[Dict[str, Any]],
        start_min: Optional[int] = None
    ) -> Dict[str, Any]:
        """Prepends/appends walking legs when user picks arbitrary map points instead of fixed stations."""
        if not itinerary or not itinerary.get("legs"):
            return itinerary

        legs = list(itinerary.get("legs", []))
        polyline = list(itinerary.get("route_polyline", []))
        total_duration = itinerary.get("total_duration_min", 0.0)
        total_distance = itinerary.get("total_distance_km", 0.0)

        if custom_origin:
            first_stop = legs[0]["from_stop"]
            dist_km = haversine_km(custom_origin["lat"], custom_origin["lon"], first_stop["lat"], first_stop["lon"])
            if dist_km >= 0.03:
                dur_min = round((dist_km / 4.5) * 60, 1)
                walk_leg = {
                    "step": 0,
                    "from_stop": custom_origin,
                    "to_stop": first_stop,
                    "mode": "walk",
                    "route_name": "Walk to Station",
                    "duration_min": dur_min,
                    "distance_km": round(dist_km, 2),
                    "fare": 0.0,
                    "intermediate_stops_count": 0,
                    "instruction": f"Walk {int(dist_km * 1000)}m from {custom_origin['name']} to {first_stop['name']}",
                    "geometry": [[custom_origin["lat"], custom_origin["lon"]], [first_stop["lat"], first_stop["lon"]]]
                }
                legs.insert(0, walk_leg)
                polyline = [[custom_origin["lat"], custom_origin["lon"]]] + polyline
                total_duration += dur_min
                total_distance += dist_km
            itinerary["origin"] = custom_origin

        if custom_dest:
            last_stop = legs[-1]["to_stop"]
            dist_km = haversine_km(last_stop["lat"], last_stop["lon"], custom_dest["lat"], custom_dest["lon"])
            if dist_km >= 0.03:
                dur_min = round((dist_km / 4.5) * 60, 1)
                walk_leg = {
                    "step": len(legs) + 1,
                    "from_stop": last_stop,
                    "to_stop": custom_dest,
                    "mode": "walk",
                    "route_name": "Walk to Destination",
                    "duration_min": dur_min,
                    "distance_km": round(dist_km, 2),
                    "fare": 0.0,
                    "intermediate_stops_count": 0,
                    "instruction": f"Walk {int(dist_km * 1000)}m from {last_stop['name']} to {custom_dest['name']}",
                    "geometry": [[last_stop["lat"], last_stop["lon"]], [custom_dest["lat"], custom_dest["lon"]]]
                }
                legs.append(walk_leg)
                polyline = polyline + [[custom_dest["lat"], custom_dest["lon"]]]
                total_duration += dur_min
                total_distance += dist_km
            itinerary["destination"] = custom_dest

        for idx, leg in enumerate(legs):
            leg["step"] = idx + 1

        itinerary["legs"] = legs
        itinerary["route_polyline"] = polyline
        itinerary["total_duration_min"] = round(total_duration, 1)
        itinerary["total_distance_km"] = round(total_distance, 2)
        if start_min is not None:
            self._apply_schedule(itinerary, start_min)
        return itinerary

    def _format_itinerary(
        self,
        origin_id: str,
        dest_id: str,
        path: List[Dict[str, Any]],
        start_min: Optional[int] = None
    ) -> Dict[str, Any]:
        """Consolidates consecutive edges of the same transit line into readable itinerary legs."""
        if not path:
            return None

        # Group consecutive edges sharing the same mode and route_id
        grouped_legs = []
        current_group = []
        for edge in path:
            if not current_group:
                current_group.append(edge)
            else:
                last_edge = current_group[-1]
                if edge["mode"] == last_edge["mode"] and edge["route_id"] == last_edge["route_id"]:
                    current_group.append(edge)
                else:
                    grouped_legs.append(current_group)
                    current_group = [edge]
        if current_group:
            grouped_legs.append(current_group)

        legs = []
        total_duration, total_distance, total_fare = 0.0, 0.0, 0.0
        all_coords, modes_used = [], set()

        for idx, group in enumerate(grouped_legs):
            first_edge, last_edge = group[0], group[-1]
            from_s, to_s = self.stops[first_edge["from"]], self.stops[last_edge["to"]]

            mode = first_edge["mode"]
            route = self.routes.get(first_edge["route_id"])
            route_name = route.short_name if route else ("Walking Transfer" if mode == "walk" else "Transit")

            dur = sum(e["duration"] for e in group)
            dist = sum(e["distance"] for e in group)
            edge_fare_sum = sum(e["fare"] for e in group)
            fare = self._compute_leg_fare(
                mode=mode,
                route_id=first_edge.get("route_id"),
                from_stop_id=from_s.id,
                to_stop_id=to_s.id,
                dist_km=dist,
                edge_fare_sum=edge_fare_sum,
            )
            stop_cnt = len(group)

            total_duration += dur
            total_distance += dist
            total_fare += fare
            modes_used.add(mode)

            group_geom = []
            for e in group:
                geom = e.get("geometry", [[self.stops[e["from"]].lat, self.stops[e["from"]].lon], [self.stops[e["to"]].lat, self.stops[e["to"]].lon]])
                group_geom.extend(geom)
                all_coords.extend(geom)

            # Build human-readable step instruction
            if mode == "walk":
                instruction = f"Walk {int(dist * 1000)}m from {from_s.name} to {to_s.name}"
            elif mode == "metro":
                s_txt = f" ({stop_cnt} stops)" if stop_cnt > 1 else ""
                instruction = f"Take Kochi Metro ({route_name}) from {from_s.name} to {to_s.name}{s_txt}"
            elif mode == "water_metro":
                s_txt = f" ({stop_cnt} stops)" if stop_cnt > 1 else ""
                instruction = f"Take Water Metro Ferry ({route_name}) from {from_s.name} to {to_s.name}{s_txt}"
            elif mode == "city_boat":
                s_txt = f" ({stop_cnt} stops)" if stop_cnt > 1 else ""
                instruction = f"Take Kochi City Boat / Ferry ({route_name}) from {from_s.name} to {to_s.name}{s_txt}"
            else:  # bus
                s_txt = f" ({stop_cnt} stops)" if stop_cnt > 1 else ""
                bus_label = "Feeder Bus" if (route and route.agency == "FeederBus") else (route.agency if route else "Bus")
                instruction = f"Take {bus_label} ({route_name}) from {from_s.name} to {to_s.name}{s_txt}"

            legs.append({
                "step": idx + 1,
                "from_stop": from_s.to_dict(),
                "to_stop": to_s.to_dict(),
                "mode": mode,
                "route_id": first_edge.get("route_id"),
                "route_name": route_name,
                "duration_min": round(dur, 1),
                "distance_km": round(dist, 2),
                "fare": round(fare, 2),
                "intermediate_stops_count": stop_cnt,
                "instruction": instruction,
                "geometry": group_geom
            })

        origin_s, dest_s = self.stops[origin_id], self.stops[dest_id]
        transit_legs = [l for l in legs if l["mode"] != "walk"]
        transfer_count = max(0, len(transit_legs) - 1)

        tot_dist = round(total_distance, 2)
        tot_fare = round(total_fare, 2)

        return self._apply_schedule({
            "origin": origin_s.to_dict(),
            "destination": dest_s.to_dict(),
            "total_duration_min": round(total_duration, 1),
            "total_distance_km": tot_dist,
            "total_fare": tot_fare,
            "kochi1_card_fare": round(tot_fare * 0.8, 2),
            "co2_saved_kg": round(tot_dist * 0.12, 2),
            "modes": list(modes_used),
            "transfer_count": transfer_count,
            "legs": legs,
            "route_polyline": all_coords
        }, start_min if start_min is not None else self._parse_departure_time(None))
