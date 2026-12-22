import os
import csv
import json
import math
import zipfile
import xml.etree.ElementTree as ET
from sqlalchemy.orm import Session
from ..db.database import SessionLocal, engine, Base
from ..db.models import Stop, Route, Edge, FareRule, Schedule

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculates distance in kilometers between two lat/lon coordinates."""
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def parse_time_to_min(val: str, min_excel_frac: float = 0.20):
    """Parses HH:MM(:SS) strings or Excel day-fraction floats into minutes from midnight."""
    if val is None:
        return None
    s = str(val).strip()
    if not s or s == "-":
        return None
    if ":" in s:
        parts = s.split(":")
        if len(parts) >= 2:
            try:
                h, m = int(parts[0]), int(parts[1])
                if 0 <= h < 28 and 0 <= m < 60:
                    return (h % 24) * 60 + m
            except ValueError:
                return None
        return None
    try:
        frac = float(s)
        if min_excel_frac <= frac <= 1.0:
            return int(round(frac * 1440)) % 1440
    except ValueError:
        pass
    return None

def read_xlsx_sheet(xlsx_path: str, sheet_idx: int = 1):
    """Simple XML-based XLSX reader (reads rows without needing heavy external dependencies)."""
    z = zipfile.ZipFile(xlsx_path)
    shared = []
    if 'xl/sharedStrings.xml' in z.namelist():
        tree = ET.fromstring(z.read('xl/sharedStrings.xml'))
        for si in tree.iter('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si'):
            shared.append(''.join(t.text for t in si.iter('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t') if t.text))
    
    sheet_file = f'xl/worksheets/sheet{sheet_idx}.xml'
    if sheet_file not in z.namelist():
        return []
    
    tree = ET.fromstring(z.read(sheet_file))
    rows = []
    for row in tree.iter('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}row'):
        row_vals = []
        for c in row.iter('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}c'):
            t, v = c.attrib.get('t'), c.find('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}v')
            val = ''
            if v is not None and v.text is not None:
                val = v.text
                if t == 's' and val.isdigit() and int(val) < len(shared):
                    val = shared[int(val)]
            row_vals.append(val)
        if any(row_vals):
            rows.append(row_vals)
    return rows

def ingest_all(db: Session):
    """
    Ingests official transit datasets (Kochi Metro GTFS, Water Metro, Feeder Buses)
    and constructs the spatial multimodal transit graph in SQLite.
    """
    print("Re-creating database tables...")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    # =========================================================================
    # STEP 1: INGEST KOCHI METRO (KMRL) FROM GTFS ZIP
    # =========================================================================
    metro_zip = next((os.path.join(PROJECT_ROOT, f) for f in os.listdir(PROJECT_ROOT) if f.startswith("kochi metro") and f.endswith(".zip")), None)
    metro_stops_map = {}
    metro_stop_sequence = []

    if metro_zip and os.path.exists(metro_zip):
        print(f"Ingesting KMRL GTFS Feed: {os.path.basename(metro_zip)}")
        with zipfile.ZipFile(metro_zip, 'r') as z:
            stops_file = [f for f in z.namelist() if f.endswith('stops.txt')][0]
            reader = csv.DictReader(z.read(stops_file).decode('utf-8', errors='replace').splitlines())
            for row in reader:
                stop_id = f"KMRL_{row['stop_id']}"
                s = Stop(
                    id=stop_id,
                    name=f"{row['stop_name'].strip()} Metro",
                    lat=float(row['stop_lat']),
                    lon=float(row['stop_lon']),
                    mode="metro",
                    agency="KMRL",
                    zone_id=row.get('zone_id', '')
                )
                db.add(s)
                metro_stops_map[row['stop_id']] = s

            db.add(Route(
                id="KMRL_L1",
                short_name="Metro Line 1",
                long_name="Aluva to Thripunithura",
                mode="metro",
                agency="KMRL",
                color="#1E40AF"
            ))

            st_file = [f for f in z.namelist() if f.endswith('stop_times.txt')][0]
            st_reader = csv.DictReader(z.read(st_file).decode('utf-8', errors='replace').splitlines())
            trip_stops = {}
            for row in st_reader:
                tid = row['trip_id']
                trip_stops.setdefault(tid, []).append((int(row['stop_sequence']), row['stop_id']))

            longest_trip = max(trip_stops.values(), key=len)
            longest_trip.sort(key=lambda x: x[0])
            metro_stop_sequence = [item[1] for item in longest_trip]

        for i in range(len(metro_stop_sequence) - 1):
            s1_id, s2_id = metro_stop_sequence[i], metro_stop_sequence[i+1]
            if s1_id in metro_stops_map and s2_id in metro_stops_map:
                s1, s2 = metro_stops_map[s1_id], metro_stops_map[s2_id]
                dist = haversine_km(s1.lat, s1.lon, s2.lat, s2.lon)
                dur = round((dist / 36.0) * 60 + 0.5, 1) # Speed ~36km/h + dwell time
                geom = json.dumps([[s1.lat, s1.lon], [s2.lat, s2.lon]])

                # Forward & Backward Edges (heuristic per-hop fare; exact ticket fare uses FareRule table)
                db.add(Edge(route_id="KMRL_L1", from_stop_id=s1.id, to_stop_id=s2.id, mode="metro", distance_km=round(dist, 2), duration_min=max(dur, 1.5), fare=5.0, geometry=geom))
                db.add(Edge(route_id="KMRL_L1", from_stop_id=s2.id, to_stop_id=s1.id, mode="metro", distance_km=round(dist, 2), duration_min=max(dur, 1.5), fare=5.0, geometry=geom))

        # Ingest official KMRL fare_attributes.txt & fare_rules.txt
        with zipfile.ZipFile(metro_zip, 'r') as z:
            fa_files = [f for f in z.namelist() if f.endswith('fare_attributes.txt')]
            fr_files = [f for f in z.namelist() if f.endswith('fare_rules.txt')]
            if fa_files and fr_files:
                fa_reader = csv.DictReader(z.read(fa_files[0]).decode('utf-8', errors='replace').splitlines())
                kmrl_prices = {r['fare_id'].strip(): float(r['price']) for r in fa_reader if r.get('fare_id') and r.get('price')}
                fr_reader = csv.DictReader(z.read(fr_files[0]).decode('utf-8', errors='replace').splitlines())
                kmrl_fare_cnt = 0
                for r in fr_reader:
                    fid = (r.get('fare_id') or '').strip()
                    oid = (r.get('origin_id') or '').strip()
                    did = (r.get('destination_id') or '').strip()
                    if fid in kmrl_prices and oid and did:
                        db.add(FareRule(mode="metro", origin_id=f"KMRL_{oid}", destination_id=f"KMRL_{did}", fare=kmrl_prices[fid]))
                        kmrl_fare_cnt += 1
                print(f"Successfully ingested {kmrl_fare_cnt} KMRL Metro Fare Rules.")

            # Ingest KMRL Metro departure schedule from stop_times.txt
            st_sched_reader = csv.DictReader(z.read(st_file).decode('utf-8', errors='replace').splitlines())
            kmrl_sched_seen = set()
            kmrl_sched_objs = []
            for row in st_sched_reader:
                raw_sid = (row.get('stop_id') or '').strip()
                dep_m = parse_time_to_min(row.get('departure_time') or row.get('arrival_time') or '')
                if raw_sid in metro_stops_map and dep_m is not None:
                    key = ("KMRL_L1", f"KMRL_{raw_sid}", dep_m)
                    if key not in kmrl_sched_seen:
                        kmrl_sched_seen.add(key)
                        kmrl_sched_objs.append(Schedule(route_id="KMRL_L1", stop_id=f"KMRL_{raw_sid}", mode="metro", departure_min=dep_m))
            db.bulk_save_objects(kmrl_sched_objs)
            print(f"Successfully ingested {len(kmrl_sched_objs)} KMRL Metro Departure Times.")
        print(f"Successfully ingested {len(metro_stops_map)} Metro Stations.")

    # =========================================================================
    # STEP 2: INGEST KOCHI WATER METRO (KWML)
    # =========================================================================
    wm_path = os.path.join(PROJECT_ROOT, "FINIAL EXCEL COMPLETE 2nd version.xlsx")
    wm_stops_map = {}
    if os.path.exists(wm_path):
        print("Ingesting Water Metro (KWML) dataset...")
        stops_rows = read_xlsx_sheet(wm_path, sheet_idx=2)
        default_coords = {"S10": (9.9892, 76.2698), "S11": (10.0125, 76.2736), "S6": (9.9800, 76.3334)}

        header = [h.lower() for h in stops_rows[0]]
        id_idx, name_idx = header.index("stop_id"), header.index("stop_name")
        lat_idx = header.index("stop_lat") if "stop_lat" in header else -1
        lon_idx = header.index("stop_lon") if "stop_lon" in header else -1

        for r in stops_rows[1:]:
            if len(r) > max(id_idx, name_idx):
                sid, name = r[id_idx].strip(), r[name_idx].strip()
                lat = float(r[lat_idx]) if (lat_idx != -1 and len(r) > lat_idx and r[lat_idx]) else None
                lon = float(r[lon_idx]) if (lon_idx != -1 and len(r) > lon_idx and r[lon_idx]) else None
                
                if (not lat or not lon) and sid in default_coords:
                    lat, lon = default_coords[sid]
                
                if lat and lon:
                    stop_obj = Stop(id=f"WM_{sid}", name=f"{name} Water Metro", lat=lat, lon=lon, mode="water_metro", agency="KWML")
                    db.add(stop_obj)
                    wm_stops_map[sid] = stop_obj

        wm_routes_data = [
            ("WM_R1", "VYT-KKD", "Vyttila to Kakkanad", ["S1", "S6", "S2"]),
            ("WM_R2", "HCT-VYP-FKI", "High Court to Fort Kochi via Vypin", ["S7", "S5", "S8"]),
            ("WM_R3", "HCT-MAT-WLI", "High Court to Mattancherry & Willingdon", ["S7", "S13", "S9"]),
            ("WM_R4", "CRL-ELR-SCR-HCT", "Cheranalloor to High Court", ["S4", "S3", "S12", "S11", "S10", "S7"]),
            ("WM_R5", "SCR-ELR-CRL", "South Chittoor to Cheranalloor via Eloor", ["S12", "S3", "S4"])
        ]

        for rid, sname, lname, seq in wm_routes_data:
            db.add(Route(id=rid, short_name=sname, long_name=lname, mode="water_metro", agency="KWML", color="#0D9488"))
            for i in range(len(seq) - 1):
                s1_id, s2_id = seq[i], seq[i+1]
                if s1_id in wm_stops_map and s2_id in wm_stops_map:
                    s1, s2 = wm_stops_map[s1_id], wm_stops_map[s2_id]
                    dist = haversine_km(s1.lat, s1.lon, s2.lat, s2.lon)
                    dur = round((dist / 15.0) * 60 + 2.0, 1) # Boat speed ~15km/h
                    geom = json.dumps([[s1.lat, s1.lon], [s2.lat, s2.lon]])

                    db.add(Edge(route_id=rid, from_stop_id=s1.id, to_stop_id=s2.id, mode="water_metro", distance_km=round(dist, 2), duration_min=max(dur, 4.0), fare=20.0, geometry=geom))
                    db.add(Edge(route_id=rid, from_stop_id=s2.id, to_stop_id=s1.id, mode="water_metro", distance_km=round(dist, 2), duration_min=max(dur, 4.0), fare=20.0, geometry=geom))

        # Ingest Water Metro Fare Attributes & Fare Rules (Sheets 7 & 8)
        fare_attr_rows = read_xlsx_sheet(wm_path, sheet_idx=7)
        fare_rule_rows = read_xlsx_sheet(wm_path, sheet_idx=8)
        fare_price_map = {}
        for r in fare_attr_rows[1:]:
            if len(r) >= 2 and r[0] and r[1]:
                try:
                    fare_price_map[r[0].strip()] = float(r[1])
                except ValueError:
                    pass
        seen_wm_fares = set()
        for r in fare_rule_rows[1:]:
            if len(r) >= 3 and r[0] and r[1] and r[2]:
                oid, did, fid = f"WM_{r[0].strip()}", f"WM_{r[1].strip()}", r[2].strip()
                if fid in fare_price_map and (oid, did) not in seen_wm_fares:
                    seen_wm_fares.add((oid, did))
                    db.add(FareRule(mode="water_metro", origin_id=oid, destination_id=did, fare=fare_price_map[fid]))
        print(f"Successfully ingested {len(wm_stops_map)} Water Metro Jetties and {len(wm_routes_data)} Routes.")

        # Ingest Water Metro departure schedule (Sheets 5 Trips & 6 Stops_times)
        wm_trip_route = {}
        for r in read_xlsx_sheet(wm_path, sheet_idx=5)[1:]:
            if len(r) >= 3 and r[0] and r[2]:
                wm_trip_route[r[2].strip()] = f"WM_{r[0].strip()}"
        wm_sched_seen = set()
        wm_sched_objs = []
        for r in read_xlsx_sheet(wm_path, sheet_idx=6)[1:]:
            if len(r) >= 4 and r[0] and r[1]:
                rid = wm_trip_route.get(r[0].strip())
                sid = r[1].strip()
                dep_m = parse_time_to_min(r[3] or r[2])
                if rid and sid in wm_stops_map and dep_m is not None:
                    key = (rid, f"WM_{sid}", dep_m)
                    if key not in wm_sched_seen:
                        wm_sched_seen.add(key)
                        wm_sched_objs.append(Schedule(route_id=rid, stop_id=f"WM_{sid}", mode="water_metro", departure_min=dep_m))
        db.bulk_save_objects(wm_sched_objs)
        print(f"Successfully ingested {len(wm_sched_objs)} Water Metro Departure Times.")

    # =========================================================================
    # STEP 3: INGEST FEEDER BUSES (Kakkanad, Kalamassery, MG & Kadavanthra Excel)
    # =========================================================================
    feeder_stops_def = [
        ("BUS_MUTTOM", "Muttom Bus Stop", 10.0725, 76.3331),
        ("BUS_KLMS_MS", "Kalamassery Municipal Stand", 10.0543, 76.3315),
        ("BUS_HMT", "HMT Junction", 10.0512, 76.3395),
        ("BUS_TOSHIBA", "Toshiba Junction", 10.0435, 76.3421),
        ("BUS_VALLATHOL", "Vallathol Junction", 10.0354, 76.3442),
        ("BUS_BMC", "Bharat Mata College", 10.0261, 76.3435),
        ("BUS_CIVIL_STN", "Kakkanad Civil Station", 10.0159, 76.3419),
        ("BUS_KKD_WM", "Kakkanad Water Metro Feeder Stop", 9.9930, 76.3520),
        ("BUS_SHERATTON", "Four Points Sheraton Kakkanad", 10.0085, 76.3565),
        ("BUS_INFOPARK_P1", "Infopark Phase 1 (Rajagiri Valley)", 10.0104, 76.3606),
        ("BUS_INFOPARK_P2", "Infopark Phase 2", 10.0028, 76.3689),
        ("BUS_RAJAGIRI", "Rajagiri College of Social Sciences / RSET", 10.0541, 76.3542),
        ("BUS_CUSAT", "CUSAT University Campus", 10.0441, 76.3275),
        ("BUS_MED_COLL", "Govt. Medical College Kalamassery", 10.0594, 76.3533),
        ("BUS_GOVT_ITI", "Govt. ITI Kalamassery", 10.0538, 76.3482),
        ("BUS_THORAPPU", "Manalimukku / Thorappu Feeder Stop", 10.0639, 76.3623),
        ("BUS_STARTUP", "Kerala Startup Mission Kalamassery", 10.0560, 76.3548),
        ("BUS_MG_METRO", "MG Road Feeder Bus Stop", 9.9835, 76.2824),
        ("BUS_HIGH_COURT", "High Court Feeder Stop", 9.9845, 76.2735),
        ("BUS_MENAKA", "Menaka Junction", 9.9782, 76.2778),
        ("BUS_EKM_JETTY", "Ernakulam Boat Jetty", 9.9712, 76.2798),
        ("BUS_SOUTH_MS", "Ernakulam South Bus Stop", 9.9675, 76.2892),
        ("BUS_MAHARAJAS", "Maharajas Metro Feeder Stop", 9.9731, 76.2846),
        ("BUS_KADAVANTHRA", "Kadavanthra Junction", 9.9682, 76.2995),
        ("BUS_SHIPYARD", "Cochin Shipyard", 9.9575, 76.2934),
        ("BUS_NAVAL_BASE", "Naval Base Feeder Stop", 9.9439, 76.2833),
        ("BUS_EDAP_JN", "Edappally Toll Bus Stop", 10.0245, 76.3090),
        ("BUS_OBERON", "Oberon Mall Feeder Stop", 10.0142, 76.3114),
        ("BUS_PIPELINE", "Pipeline Junction Feeder Stop", 10.0049, 76.3118),
        ("BUS_CHALIKKAVATTOM", "Chalikkavattom Feeder Stop", 9.9792, 76.3174),
        ("BUS_WELCARE", "Welcare Hospital Vyttila", 9.9690, 76.3183),
        ("BUS_JANATHA", "Janatha Junction Kadavanthra", 9.9695, 76.3100),
        ("BUS_ELAMKULAM", "Elamkulam Metro Feeder Stop", 9.9670, 76.3082),
        ("BUS_MANORAMA", "Manorama Junction", 9.9656, 76.2947),
        ("BUS_OLD_PASSPORT", "Old Passport Office Panampilly", 9.9635, 76.2974),
        ("BUS_KOITHARA", "Koithara Park Panampilly", 9.9612, 76.3018),
    ]

    feeder_stops_map = {}
    for sid, name, lat, lon in feeder_stops_def:
        s = Stop(id=sid, name=name, lat=lat, lon=lon, mode="bus", agency="FeederBus")
        db.add(s)
        feeder_stops_map[sid] = s

    feeder_routes = [
        ("BUS_R1", "KLM-INFO", "Kalamassery to Infopark Express", ["BUS_MUTTOM", "BUS_KLMS_MS", "BUS_HMT", "BUS_TOSHIBA", "BUS_VALLATHOL", "BUS_BMC", "BUS_CIVIL_STN", "BUS_KKD_WM", "BUS_SHERATTON", "BUS_INFOPARK_P1", "BUS_INFOPARK_P2"], "#EA580C"),
        ("BUS_R2", "KLM-RSET-CUSAT", "Kalamassery - Rajagiri - CUSAT Campus Feeder", ["BUS_KLMS_MS", "BUS_CUSAT", "BUS_HMT", "BUS_GOVT_ITI", "BUS_RAJAGIRI", "BUS_STARTUP", "BUS_MED_COLL", "BUS_THORAPPU", "BUS_CIVIL_STN"], "#F59E0B"),
        ("BUS_R3", "MGRD-HC-KDV", "MG Road - High Court - Naval Base Circular", ["BUS_MG_METRO", "BUS_HIGH_COURT", "BUS_MENAKA", "BUS_EKM_JETTY", "BUS_SOUTH_MS", "BUS_MAHARAJAS", "BUS_KADAVANTHRA", "BUS_SHIPYARD", "BUS_NAVAL_BASE", "BUS_MG_METRO"], "#10B981"),
        ("BUS_R4", "KKD-EXPRESS", "Rajagiri Kakkanad - Infopark Shuttle", ["BUS_RAJAGIRI", "BUS_CIVIL_STN", "BUS_INFOPARK_P1"], "#8B5CF6"),
        ("BUS_R5", "KDV-CIRCLE", "Kadavanthra 12HR Circle (Edappally - Vyttila - Panampilly)", ["BUS_EDAP_JN", "BUS_OBERON", "BUS_PIPELINE", "BUS_CHALIKKAVATTOM", "BUS_WELCARE", "BUS_JANATHA", "BUS_ELAMKULAM", "BUS_KADAVANTHRA", "BUS_MANORAMA", "BUS_OLD_PASSPORT", "BUS_KOITHARA", "BUS_KADAVANTHRA"], "#EC4899"),
    ]

    for rid, sname, lname, seq, color in feeder_routes:
        db.add(Route(id=rid, short_name=sname, long_name=lname, mode="bus", agency="FeederBus", color=color))
        for i in range(len(seq) - 1):
            s1_id, s2_id = seq[i], seq[i+1]
            s1, s2 = feeder_stops_map[s1_id], feeder_stops_map[s2_id]
            dist = haversine_km(s1.lat, s1.lon, s2.lat, s2.lon)
            dur = round((dist / 20.0) * 60 + 1.0, 1) # Bus speed ~20km/h
            geom = json.dumps([[s1.lat, s1.lon], [s2.lat, s2.lon]])

            db.add(Edge(route_id=rid, from_stop_id=s1.id, to_stop_id=s2.id, mode="bus", distance_km=round(dist, 2), duration_min=max(dur, 2.0), fare=5.0, geometry=geom))
            db.add(Edge(route_id=rid, from_stop_id=s2.id, to_stop_id=s1.id, mode="bus", distance_km=round(dist, 2), duration_min=max(dur, 2.0), fare=5.0, geometry=geom))

    # Parse Excel fare sheets from Kakkanad & Kalamassery workbooks into canonical BUS_* fare_rules
    excel_name_to_stop_id = {
        "kalamassery ms": "BUS_KLMS_MS",
        "kalamassery_metro_station": "BUS_KLMS_MS",
        "hmt jn.": "BUS_HMT",
        "toshiba jn.": "BUS_TOSHIBA",
        "vallathol jn.": "BUS_VALLATHOL",
        "bharat mata college": "BUS_BMC",
        "kakkanad jn.": "BUS_CIVIL_STN",
        "kakkanad wm": "BUS_KKD_WM",
        "sheratton": "BUS_SHERATTON",
        "infopark phase 1": "BUS_INFOPARK_P1",
        "infopark phase 2": "BUS_INFOPARK_P2",
        "medical_college": "BUS_MED_COLL",
        "rajagiri_college": "BUS_RAJAGIRI",
        "cusat": "BUS_CUSAT",
        "manalimukku/thorappu": "BUS_THORAPPU",
    }
    seen_bus_fares = set()

    def _add_bus_fare(o_id: str, d_id: str, fare_val: float):
        if (o_id, d_id) not in seen_bus_fares:
            seen_bus_fares.add((o_id, d_id))
            db.add(FareRule(mode="bus", origin_id=o_id, destination_id=d_id, fare=fare_val))

    for xlsx_name, sheets in [("KAKKANAD INFO PARK.xlsx", (2, 3)), ("KALAMASSERY.xlsx", (2,))]:
        fpath = os.path.join(PROJECT_ROOT, xlsx_name)
        if not os.path.exists(fpath):
            continue
        for sidx in sheets:
            for r in read_xlsx_sheet(fpath, sheet_idx=sidx):
                raw_o, raw_d, raw_f = None, None, None
                if len(r) >= 5 and r[0].isdigit() and r[2].isdigit():
                    raw_o, raw_d, raw_f = r[1].strip(), r[3].strip(), r[4]
                elif len(r) >= 3 and r[2].isdigit() and "_" in r[0]:
                    raw_o, raw_d, raw_f = r[0].strip(), r[1].strip(), r[2]
                if not raw_o or not raw_d or not raw_f:
                    continue
                try:
                    fare_val = float(raw_f)
                except ValueError:
                    continue

                o_id = excel_name_to_stop_id.get(raw_o.lower(), raw_o)
                d_id = excel_name_to_stop_id.get(raw_d.lower(), raw_d)
                _add_bus_fare(o_id, d_id, fare_val)
                # Mirror Muttom Feeder stop fares alongside Kalamassery MS
                if o_id == "BUS_KLMS_MS":
                    _add_bus_fare("BUS_MUTTOM", d_id, fare_val)
                if d_id == "BUS_KLMS_MS":
                    _add_bus_fare(o_id, "BUS_MUTTOM", fare_val)

    print(f"Successfully ingested {len(feeder_stops_def)} Feeder Bus Stops and {len(feeder_routes)} Routes.")

    # Ingest Feeder Bus departure schedules from Excel timetables
    bus_sched_seen = set()
    bus_sched_objs = []

    def _add_bus_sched(rid: str, sid: str, raw_val: str):
        dep_m = parse_time_to_min(raw_val, min_excel_frac=0.22)
        if dep_m is not None and sid in feeder_stops_map:
            key = (rid, sid, dep_m)
            if key not in bus_sched_seen:
                bus_sched_seen.add(key)
                bus_sched_objs.append(Schedule(route_id=rid, stop_id=sid, mode="bus", departure_min=dep_m))

    # 1. KAKKANAD INFO PARK.xlsx (BUS_R1 & BUS_R4)
    kkd_path = os.path.join(PROJECT_ROOT, "KAKKANAD INFO PARK.xlsx")
    if os.path.exists(kkd_path):
        col_map = {1: "BUS_MUTTOM", 2: "BUS_KLMS_MS", 5: "BUS_CIVIL_STN", 8: "BUS_KKD_WM", 11: "BUS_INFOPARK_P1", 14: "BUS_INFOPARK_P2", 17: "BUS_INFOPARK_P1"}
        for r in read_xlsx_sheet(kkd_path, sheet_idx=1)[3:]:
            for cidx, sid in col_map.items():
                if len(r) > cidx:
                    _add_bus_sched("BUS_R1", sid, r[cidx])
                    if sid in ("BUS_CIVIL_STN", "BUS_INFOPARK_P1"):
                        _add_bus_sched("BUS_R4", sid, r[cidx])

    # 2. KALAMASSERY.xlsx (BUS_R2)
    klm_path = os.path.join(PROJECT_ROOT, "KALAMASSERY.xlsx")
    if os.path.exists(klm_path):
        col_map = {1: "BUS_MUTTOM", 3: "BUS_KLMS_MS", 5: "BUS_RAJAGIRI", 7: "BUS_CUSAT", 10: "BUS_MED_COLL"}
        for r in read_xlsx_sheet(klm_path, sheet_idx=1)[3:]:
            for cidx, sid in col_map.items():
                if len(r) > cidx:
                    _add_bus_sched("BUS_R2", sid, r[cidx])
                    if sid == "BUS_RAJAGIRI":
                        _add_bus_sched("BUS_R4", sid, r[cidx])

    # 3. MG & KDV.xlsx (BUS_R3 & BUS_R5)
    mg_path = os.path.join(PROJECT_ROOT, "MG & KDV.xlsx")
    if os.path.exists(mg_path):
        col_map_mg = {1: "BUS_MG_METRO", 2: "BUS_HIGH_COURT", 3: "BUS_EKM_JETTY", 4: "BUS_SOUTH_MS", 5: "BUS_SHIPYARD", 6: "BUS_NAVAL_BASE", 7: "BUS_MAHARAJAS"}
        for r in read_xlsx_sheet(mg_path, sheet_idx=1)[12:]:
            for cidx, sid in col_map_mg.items():
                if len(r) > cidx:
                    _add_bus_sched("BUS_R3", sid, r[cidx])
        col_map_kdv = {0: "BUS_EDAP_JN", 1: "BUS_CHALIKKAVATTOM", 2: "BUS_KADAVANTHRA", 3: "BUS_OLD_PASSPORT", 4: "BUS_KOITHARA"}
        for r in read_xlsx_sheet(mg_path, sheet_idx=2)[2:]:
            for cidx, sid in col_map_kdv.items():
                if len(r) > cidx:
                    _add_bus_sched("BUS_R5", sid, r[cidx])

    db.bulk_save_objects(bus_sched_objs)
    print(f"Successfully ingested {len(bus_sched_objs)} Feeder Bus Departure Times.")
    db.flush()

    # =========================================================================
    # STEP 4: CREATE MULTIMODAL INTERCHANGE / WALKING TRANSFER EDGES (SPATIAL GRID)
    # =========================================================================
    all_stops = db.query(Stop).all()
    transfers_count = 0
    transfer_edges = []

    # Spatial grid bucketing (~0.005 deg ≈ 550m) for O(N) neighbor lookup
    cell_size = 0.005
    grid = {}
    for s in all_stops:
        cell = (int(s.lat / cell_size), int(s.lon / cell_size))
        grid.setdefault(cell, []).append(s)

    seen_pairs = set()
    for s1 in all_stops:
        cx, cy = int(s1.lat / cell_size), int(s1.lon / cell_size)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for s2 in grid.get((cx + dx, cy + dy), ()):
                    if s1.id >= s2.id:
                        continue
                    pair = (s1.id, s2.id)
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)

                    # Cross-mode transfer within 500m; bus-to-bus / boat-to-boat transfer within 150m
                    if s1.mode != s2.mode:
                        max_dist = 0.50
                    elif s1.mode in ("bus", "city_boat") and s2.mode == s1.mode:
                        max_dist = 0.15
                    else:
                        continue

                    dist = haversine_km(s1.lat, s1.lon, s2.lat, s2.lon)
                    if dist <= max_dist:
                        walk_dur = round(dist * 13.3 + 1.5, 1) # Walk ~4.5 km/h + 1.5min transfer overhead
                        geom = json.dumps([[s1.lat, s1.lon], [s2.lat, s2.lon]])
                        transfer_edges.append(Edge(route_id=None, from_stop_id=s1.id, to_stop_id=s2.id, mode="walk", distance_km=round(dist, 3), duration_min=max(walk_dur, 1.5), fare=0.0, geometry=geom))
                        transfer_edges.append(Edge(route_id=None, from_stop_id=s2.id, to_stop_id=s1.id, mode="walk", distance_km=round(dist, 3), duration_min=max(walk_dur, 1.5), fare=0.0, geometry=geom))
                        transfers_count += 2

    db.bulk_save_objects(transfer_edges)
    db.commit()
    print(f"Successfully created {transfers_count} Multimodal Transfer Edges.")
    print("Database Ingestion Complete! SQLite database 'smartroute.db' ready.")

if __name__ == "__main__":
    db = SessionLocal()
    try:
        ingest_all(db)
    finally:
        db.close()
