# 🎓 smartRoute: Viva Voce & Code Explanation Guide

> **Project Name**: smartRoute – AI-Enabled Multimodal Mobility-as-a-Service (MaaS) Platform  
> **Milestone**: 50% Complete (Real Fares, Timetable Schedules, Live Geolocation Tracking, Analytics Tab, Grounded Local LLM Assistant)  
> **Target Domain**: Greater Kochi Integrated Public Transit (Kochi Metro + Water Metro + Feeder Buses)  
> **Tech Stack**: Python 3.10+, FastAPI, SQLite / SQLAlchemy, Multimodal Dijkstra Engine, Leaflet.js, Browser Geolocation API, Local Qwen2.5-1.5B (`llama-server.exe`) / Gemini AI.

---

## 1. High-Level System Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                           FRONTEND LAYER                                │
│   Leaflet Map Dashboard • Plan / Network / Analytics & Fares Tabs       │
│   Browser Geolocation API (Live GPS & Navigation) • AI Chat Widget      │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │ REST + WebSocket APIs
                                     ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                        FASTAPI BACKEND SERVER                           │
│  `main.py` -> `routing.py`, `transit.py`, `tracking.py`, `ai_assistant` │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │
                                     ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                   MULTIMODAL DIJKSTRA ROUTING ENGINE                    │
│   • Graph Construction (74 stops, 11 routes, 182 directed edges)        │
│   • Official Station-to-Station Fare Rules (842 rules) & Kochi1 20% Off │
│   • Real Timetable Next-Departure & Wait Calculation (9,829 schedules)  │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │
                                     ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                            DATABASE LAYER                               │
│      SQLite (`smartroute.db`) created via GTFS & Excel Ingestion        │
│      Tables: `stops`, `routes`, `edges`, `fare_rules`, `schedules`      │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Core Code Modules Explanation

### 1. `backend/app/services/dijkstra.py` (Routing Engine)
* **`haversine_km(lat1, lon1, lat2, lon2)`**: Computes the spherical distance in kilometers between two GPS coordinates using the Haversine formula:
  $$d = 2R \arcsin\left(\sqrt{\sin^2\left(\frac{\Delta \phi}{2}\right) + \cos(\phi_1)\cos(\phi_2)\sin^2\left(\frac{\Delta \lambda}{2}\right)}\right)$$
* **`_build_graph()`**: Loads all stops and directed edges from the database into an adjacency list dictionary: `adj[from_stop_id] = [{to, mode, route_id, duration, distance, fare, geometry}]`.
* **`find_shortest_path(origin_id, destination_id, preference)`**:
  - Uses Python's `heapq` (Min-Heap Priority Queue) for $O((E + V) \log V)$ pathfinding.
  - State tracked in queue: `(cost, count, current_stop_id, last_mode, path_edges)`.
  - **Dynamic Weight Calculation**:
    - **Fastest**: weight = travel duration + transfer penalty (+2.5 to 4 min) when switching between public transit modes.
    - **Cheapest**: weight = fare + (duration $\times$ 0.1).
    - **Greenest**: weight = duration + eco penalty (Walk: 0, Water Metro: 0.5, Metro: 1.0, Bus: 3.0).
* **`_compute_leg_fare(...)`**: Resolves fares for grouped legs using the official `fare_rules` matrix (e.g., **625** KMRL Metro station-to-station slab fares ₹10–₹60, Water Metro corridor fares, Feeder Bus route fares) rather than summing raw per-hop estimates.
* **`_apply_schedule(...)` & `_next_departure(...)`**: Uses the ingested `schedules` table (**9,829** departures) with binary search (`bisect_left`) to compute real `departure_time`, `arrival_time`, transfer `wait_min`, and `(+1d)` next-day rollover from a user's chosen `HH:MM` departure time or current clock time.
* **`_format_itinerary(...)`**: Consolidates consecutive stops on the same line into readable instructions with fares and timetable windows.

---

### 2. `backend/app/services/data_ingestion.py` (Data Pipeline)
* **Step 1 (KMRL Metro)**: Reads the official GTFS ZIP feed (`kochi metro-20250918T165935Z-1-001.zip`), populating **25** metro stations, Metro Line 1 edges, **625** `fare_rules`, and **8,976** `schedules`.
* **Step 2 (KWML Water Metro)**: Reads `FINIAL EXCEL COMPLETE 2nd version.xlsx` to ingest **13** jetties, **5** ferry routes, **285** departures, and corridor fare rules.
* **Step 3 (Feeder Buses)**: Ingests **36** feeder bus stops, **5** routes, **568** departures from `KAKKANAD INFO PARK.xlsx`, `KALAMASSERY.xlsx`, and `MG & KDV.xlsx`, plus official route fares.
* **Step 4 (Multimodal Transfer Links)**: Computes Haversine distances across stops of *different modes* (`≤ 500m`) and creates **28** bidirectional walking interchange edges (**182** total directed edges).

---

### 3. `backend/main.py` & Routers (`routing.py`, `transit.py`, `tracking.py`, `ai_assistant.py`)
* **`main.py`**: Initializes FastAPI, enables CORS, mounts frontend static files, and serves `/` and `/docs`.
* **`routing.py`**: `POST /api/routing/plan` accepts stop IDs or GPS coordinates, optimization `preference`, and optional `departure_time` (`HH:MM`).
* **`transit.py`**: `GET /api/transit/stops`, `/routes`, `/network-graph`, and `/analytics` (live DB KPIs, mode fare slabs, and route operating windows).
* **`tracking.py`**: `GET /api/tracking/vehicles`, `POST /api/tracking/update`, and WebSocket `/api/tracking/ws` for live vehicle movement.
* **`ai_assistant.py`**: `POST /api/ai/chat` extracts stops/aliases & clock times (`"Aluva to Infopark"`, `"Rajagiri to Fort Kochi at 08:30"`), computes exact Dijkstra itineraries with `grounded-transit` formatting, and uses local **Qwen2.5-1.5B-Instruct** (`llama-server.exe`) or optional **Gemini 2.5 Flash** (`GEMINI_API_KEY`) for open-ended conversation.

---

## 3. Top 10 Viva Voce Questions & Answers

### Q1: Why did you choose Dijkstra's algorithm for journey planning?
**Answer**: BFS only works for unweighted graphs. In a real multimodal transit network, edges have varying weights (travel times, fares, walking transfers). Dijkstra’s algorithm guarantees finding the optimal shortest path in non-negative weighted graphs using a min-heap priority queue in $O((E + V) \log V)$ time complexity.

### Q2: How does your algorithm handle transfers between different transport modes?
**Answer**: Our data pipeline connects stops of different modes within 500m using synthetic `walk` transfer edges. During Dijkstra search, when the current edge mode differs from the previous edge mode, a transfer time penalty (2.5 to 4 minutes) is added to the cost function to reflect real-world waiting and walking time.

### Q3: How do map pick clicks work when the user clicks an arbitrary location on the map?
**Answer**: When a user clicks a custom point, `find_nearest_stop()` finds the closest transit stop using Haversine distance. `_attach_custom_endpoints()` then prepends/appends a walking leg from the custom map point to the nearest station.

### Q4: What datasets did you integrate?
**Answer**: 
1. Official GTFS Feed from **Kochi Metro Rail Limited (KMRL)** (**25** stations, **8,976** departure times, **625** station-to-station fare rules).
2. Official Excel dataset from **Kochi Water Metro Limited (KWML)** (**13** jetties, **5** ferry routes, **285** scheduled departures).
3. **Feeder Bus** Excel timetables (`KAKKANAD INFO PARK.xlsx`, `KALAMASSERY.xlsx`, `MG & KDV.xlsx`) covering **36** stops, **5** routes, and **568** departures across RSET/Rajagiri, CUSAT, Infopark, Kakkanad, MG Road, High Court, and Kadavanthra.

### Q5: How are fares and timetables calculated?
**Answer**: Fares are resolved per transit leg using the **842** rows in the `fare_rules` table (KMRL station slabs ₹10–₹60, KWML corridor fares, and Feeder Bus route fares) instead of summing intermediate edges, plus a 20% **Kochi1 Smart Card** discount (`total_fare * 0.8`). Timetables use binary search over the **9,829** rows in `schedules` to return each leg's exact next departure, wait minutes, and arrival time.

### Q6: What is the database schema?
**Answer**: SQLite via SQLAlchemy with **5** tables:
1. `stops`: `id`, `name`, `lat`, `lon`, `mode`, `agency`, `zone_id`.
2. `routes`: `id`, `short_name`, `long_name`, `mode`, `agency`, `color`.
3. `edges`: `id`, `route_id`, `from_stop_id`, `to_stop_id`, `mode`, `distance_km`, `duration_min`, `fare`, `geometry`.
4. `fare_rules`: `id`, `mode`, `origin_id`, `destination_id`, `fare`.
5. `schedules`: `id`, `route_id`, `stop_id`, `mode`, `departure_min`.

### Q7: How does the AI Travel Assistant work without hallucinating routes?
**Answer**: It extracts stop names/aliases and optional departure times from natural text, runs the Dijkstra engine to get exact stops, times, and fares, and returns verified `grounded-transit` responses for route/fare/schedule questions. For open-ended conversation and app guidance, it runs a local quantized **Qwen2.5-1.5B-Instruct** model via `llama-server.exe` (or **Gemini 2.5 Flash** when `GEMINI_API_KEY` is configured), guarded by mode/endpoint grounding checks.

### Q8: How are Leaflet maps, Live GPS Tracking, and Analytics integrated?
**Answer**: The frontend uses Leaflet.js for interactive tiles and mode-colored route polylines, paired with the native **Browser Geolocation API** (`getCurrentPosition()`, `watchPosition()`, `clearWatch()`) to display and move a blue user marker and drive the live navigation HUD. The **Analytics & Fares** tab queries `/api/transit/analytics` to display network KPIs, official fare ranges, route operating windows, and active trip savings vs. private cars.

### Q9: How do you measure environmental impact?
**Answer**: We calculate CO₂ saved vs private car trips using average transit emissions factors: $\text{CO}_2 \text{ Saved (kg)} = \text{Distance (km)} \times 0.12$.

### Q10: How can this system be scaled for production?
**Answer**: SQLite can be replaced with PostgreSQL + PostGIS (using our included `init_postgis.sql` migration script) for spatial indexing (`ST_DWithin`, `GIST` indices) and Redis caching for ultra-fast route lookups.

---

## 4. Quick Commands Reference

```powershell
# 1. Ingest Data & Initialize SQLite DB (stops, routes, edges, fare_rules, schedules)
python backend/run_ingestion.py

# 2. Run Multimodal Dijkstra Test Suite
python backend/test_dijkstra.py

# 3. Run FastAPI Endpoint Tests (stops, analytics, routing, AI chat)
python backend/test_api.py

# 4. Run FastAPI Backend Server
python backend/main.py

# 5. Open in Browser
# http://127.0.0.1:8000
```
