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
