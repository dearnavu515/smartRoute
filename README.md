# smartRoute: AI-Enabled Multimodal MaaS Platform

This repository contains the **50% Milestone Implementation** for the **smartRoute** platform, unifying Greater Kochi's public transit network into an integrated, schedule-aware Mobility-as-a-Service (MaaS) system.

### 1. Real Datasets & Features Integrated
- **Kochi Metro Rail Limited (KMRL)**: Official GTFS feed (**25** Metro stations, **8,976** departure times, and **625** station-to-station fare rules ₹10–₹60).
- **Kochi Water Metro (KWML)**: **13** Water Metro jetties across **5** ferry routes (`Vyttila ↔ Kakkanad`, `High Court ↔ Vypin ↔ Fort Kochi`, etc.) with **285** scheduled departures and corridor fares.
- **Feeder Buses**: **36** stops across **5** feeder routes (`Kakkanad Infopark`, `Kalamassery–RSET–CUSAT`, `MG Road–High Court–Kadavanthra`) with **568** Excel timetable departures and official route fares.
- **Multimodal Interchanges**: **28** automated walking transfer edges linking nearby hubs (`≤ 500m`), totaling **74** stops, **11** transit routes, and **182** directed graph edges.
- **Real Fares & Timetable Routing**: Station-to-station `fare_rules`, Kochi1 Smart Card 20% discount calculation, next-departure & transfer wait estimation (`Now` or custom `HH:MM`), and next-day (`+1d`) rollover.
- **Browser Geolocation & Live Navigation**: Native `navigator.geolocation` integration (*Use My Current Location*, *Start/Stop Live Tracking*, turn-by-turn live navigation HUD) plus WebSocket/HTTP `/api/tracking/vehicles` live fleet updates.
- **Analytics & Fares Tab**: Live network KPIs (`/api/transit/analytics`), active trip vs. private car savings comparison, modal distance split, official fare slabs, and route operating windows.
- **Grounded AI Travel Assistant**: Combines exact database-grounded route/fare/schedule responses (`grounded-transit`) with a local **Qwen2.5-1.5B-Instruct** GGUF server (`llama-server.exe`) and optional **Gemini 2.5 Flash** (`GEMINI_API_KEY`) for conversational guidance.

---

## 2. Quick Start

### Prerequisites
- Python 3.10+
- Install backend dependencies: `pip install -r backend/requirements.txt`

### Step 1: Rebuild Database (if needed)
```powershell
python backend/run_ingestion.py
```

### Step 2: Run the Server
From the project root:
```powershell
python backend/main.py
```

### Step 3: Open in Browser
Visit **[http://localhost:8000](http://localhost:8000)** to access the interactive **Leaflet Map Dashboard**:
- **Plan Trip**: Origin/Destination stop search, place autocomplete, map-click reverse geocoding, *Use My Current Location*, Departure Time picker, and Fastest / Cheapest / Greenest / Fewest + mode-specific routes.
- **Network & Analytics Tabs**: Mode legends, live KPIs, official fare ranges, route operating hours, and trip cost/CO₂ comparisons.
- **Live Controls & AI Chat**: *Start Live Tracking* GPS marker, *Live Vehicles* stream, *Start Live Navigation*, and the bottom-right AI Assistant widget.

---

## 3. Running Verification Tests

```powershell
# 1. Test Multimodal Dijkstra Pathfinding (fares, schedules, transfers)
python backend/test_dijkstra.py

# 2. Test FastAPI Endpoints (stops, analytics, routing, AI chat)
python backend/test_api.py
```

---

## 4. Roadmap: Remaining 50% (50% → 100%)

1. **Time-Dependent Routing & Live Delay Adaptation (60% → 70%)**
   - Make Dijkstra graph weights **time-dependent** (`dijkstra.py`) so transfer wait times from `schedules` directly influence path selection instead of only post-processing arrival times.
   - Integrate additional **KSRTC & city bus corridors** (`data_ingestion.py`) and peak-hour/delay ETA adjustments.

2. **User Profiles, Saved Trips & Unified QR Ticketing (70% → 80%)**
   - Add user authentication, saved favorites/recent journeys, and a simulated **Kochi1 Multimodal QR Pass** covering Metro + Water Metro + Feeder Bus fares.

3. **Production Database, Real Telemetry & Frontend Parity (80% → 90%)**
   - Migrate SQLite (`smartroute.db`) to **PostgreSQL + PostGIS** (`backend/init_postgis.sql`) for spatial indexing (`GIST`, `ST_DWithin`).
   - Connect live operator **GTFS-RT / GPS telemetry** feeds to `/api/tracking/update` and sync the React frontend (`frontend/src/`) + offline PWA Service Worker (`frontend/public/sw.js`).

4. **Testing, HTTPS Deployment & Final Evaluation (90% → 100%)**
   - Expand automated tests for `/api/transit/analytics`, scheduled `departure_time` edge cases, geolocation routing, and WebSocket tracking.
   - Deploy over **HTTPS** (required for mobile Browser Geolocation API) and prepare final benchmarks, architecture diagrams, and demo documentation.
