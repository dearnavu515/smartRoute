import atexit
import os
import re
import subprocess
import threading
import time
from typing import List, Optional, Tuple
import requests
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session
from ..db.database import get_db
from ..db.models import Stop, Route, Edge
from ..services.dijkstra import MultimodalRouter

router = APIRouter(prefix="/api/ai", tags=["ai"])

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DEFAULT_LOCAL_MODEL = os.path.join(_BACKEND_DIR, "models", "qwen2.5-1.5b-instruct-q4_k_m.gguf")
_LLAMA_SERVER_EXE = os.path.join(_BACKEND_DIR, "llama_bin", "llama-server.exe")
_LOCAL_LLM_URL = os.getenv("LOCAL_LLM_URL", "http://127.0.0.1:8081")
_LLAMA_PROC = None
_LOCAL_LLM_LOCK = threading.Lock()


def _stop_llama_server():
    global _LLAMA_PROC
    if _LLAMA_PROC is not None and _LLAMA_PROC.poll() is None:
        try:
            _LLAMA_PROC.terminate()
        except Exception:
            pass
    _LLAMA_PROC = None


atexit.register(_stop_llama_server)


def _ensure_local_llm_server() -> bool:
    """Ensures local llama-server.exe is running with Qwen2.5-1.5B-Instruct GGUF."""
    global _LLAMA_PROC
    model_path = os.getenv("LOCAL_LLM_MODEL_PATH", _DEFAULT_LOCAL_MODEL)
    if not os.path.exists(model_path) or not os.path.exists(_LLAMA_SERVER_EXE):
        return False

    try:
        r = requests.get(f"{_LOCAL_LLM_URL}/health", timeout=0.8)
        if r.status_code == 200:
            return True
    except Exception:
        pass

    with _LOCAL_LLM_LOCK:
        try:
            r = requests.get(f"{_LOCAL_LLM_URL}/health", timeout=0.8)
            if r.status_code == 200:
                return True
        except Exception:
            pass

        if _LLAMA_PROC is None or _LLAMA_PROC.poll() is not None:
            cmd = [
                _LLAMA_SERVER_EXE,
                "-m", model_path,
                "-c", "2048",
                "-t", str(min(6, os.cpu_count() or 4)),
                "--host", "127.0.0.1",
                "--port", "8081",
                "--no-webui",
            ]
            _LLAMA_PROC = subprocess.Popen(
                cmd,
                cwd=os.path.dirname(_LLAMA_SERVER_EXE),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        # Wait up to 20s for model load & server readiness
        for _ in range(40):
            if _LLAMA_PROC.poll() is not None:
                return False
            try:
                r = requests.get(f"{_LOCAL_LLM_URL}/health", timeout=0.8)
                if r.status_code == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
    return False


def _call_local_llm(chat_messages: List[dict], temperature: float = 0.3) -> Optional[str]:
    """Sends a multi-turn chat request to local Qwen2.5-1.5B via llama-server."""
    if not _ensure_local_llm_server():
        return None
    try:
        resp = requests.post(
            f"{_LOCAL_LLM_URL}/v1/chat/completions",
            json={
                "model": "qwen2.5-1.5b-instruct",
                "messages": chat_messages,
                "max_tokens": 520,
                "temperature": temperature,
            },
            timeout=30,
        )
        if resp.status_code == 200:
            data = resp.json()
            return (data["choices"][0]["message"]["content"] or "").strip()
    except Exception:
        return None
    return None


def _build_system_context(req: "AIChatRequest", orig: Optional[Stop], dest: Optional[Stop], top_route: Optional[dict], itinerary_preview: Optional[dict]) -> str:
    """Builds grounded Greater Kochi transit & route context for LLM replies."""
    active_ctx = ""
    if req.current_origin_name or req.current_destination_name:
        active_ctx = (
            f"\nUser's current Journey Planner selection: "
            f"Origin={req.current_origin_name or 'unset'}, "
            f"Destination={req.current_destination_name or 'unset'}."
        )

    route_ctx = ""
    if top_route and orig and dest:
        opts_summary = "; ".join(
            f"{o['title']} ({o['total_duration_min']}m, Rs.{o['total_fare']}, "
            f"{o.get('departure_time', '--')}->{o.get('arrival_time', '--')}, modes={','.join(o['modes'])})"
            for o in (itinerary_preview or {}).get("options", [])[:4]
        )
        leg_lines = "\n".join(
            f"  - Step {l['step']} [{l['mode'].upper()}]: {l['instruction']} | "
            f"{l.get('departure_time', '--')} -> {l.get('arrival_time', '--')} "
            f"(Wait {l.get('wait_min', 0)}m, Ride {l['duration_min']}m, Rs.{l['fare']})"
            for l in top_route.get("legs", [])[:8]
        )
        modes_list = ", ".join(m.replace("_", " ").title() for m in top_route.get("modes", []))
        route_ctx = (
            f"\n\nGROUND TRUTH ROUTE ({orig.name} -> {dest.name}):\n"
            f"Selected Option: {top_route.get('title', 'Best Route')}\n"
            f"Modes Used: {modes_list}\n"
            f"Schedule Window: {top_route.get('departure_time', '--')} -> {top_route.get('arrival_time', '--')} "
            f"(Travel {top_route['total_duration_min']} min, Wait {top_route.get('total_wait_min', 0)} min, {top_route['total_distance_km']} km)\n"
            f"Fare: Rs.{top_route['total_fare']} (Kochi1 Smart Card 20% off: Rs.{top_route.get('kochi1_card_fare')})\n"
            f"Exact Steps (copy stop names, modes, times, and Rs. fares verbatim):\n{leg_lines}\n"
            f"Other Available Options: {opts_summary}"
        )

    return (
        "You are the friendly smartRoute AI Assistant for Greater Kochi Multimodal Transit. "
        "Active network in this database: 25 Kochi Metro stations (KMRL), 13 Water Metro jetties (KWML), "
        "36 Feeder Bus stops (FeederBus), and walking interchanges (NO KSRTC buses in this dataset). "
        "App features: Use My Current Location, Start Live Tracking, Map Click place popup, Start Live Navigation, "
        "Departure Time picker, Analytics & Fares tab, and Kochi1 Smart Card 20% fare discount. "
        "CRITICAL GROUNDING RULE: When GROUND TRUTH ROUTE is provided below, ONLY state the exact steps, "
        "stop names, modes, departure/arrival times, and Rs. fares from GROUND TRUTH ROUTE. "
        "Never say 'ground truth' to the user—speak naturally and clearly. "
        "Never mix up AM/PM or cash fare vs Kochi1 Card fare, and never invent stops or modes. "
        "For routes with many steps, summarize clearly in numbered steps under 170 words."
        f"{active_ctx}{route_ctx}"
    )


def _is_reply_grounded(reply: str, top_route: dict) -> bool:
    """Verifies LLM route reply matches actual modes and stops without hallucinating extra transit types."""
    if not reply or not top_route:
        return False
    low = reply.lower()
    used_modes = set(top_route.get("modes", []))

    # Reject hallucinated modes absent from the computed itinerary
    if ("water metro" in low or "ferry" in low or "boat" in low) and "water_metro" not in used_modes and "city_boat" not in used_modes:
        return False
    if "feeder bus" in low and "bus" not in used_modes:
        return False
    if "kochi metro" in low and "metro" not in used_modes:
        return False
    if "ksrtc" in low or "ground truth" in low:
        return False

    # Reject clipped/incomplete output or mismatched AM/PM
    if reply.count("**") % 2 != 0 or reply[-1] not in ".!?)0123456789\"'":
        return False
    dep_t = (top_route.get("departure_time") or "").lower()
    if "am" in dep_t and "pm" in low and "pm" not in (top_route.get("arrival_time") or "").lower():
        return False

    # Require key numbers or stop references from the real route
    fare_str = str(int(round(float(top_route.get("total_fare", 0)))))
    orig_word = (top_route.get("origin", {}).get("name", "") or "").lower().split()[0]
    dest_word = (top_route.get("destination", {}).get("name", "") or "").lower().split()[0]
    has_endpoints = (not orig_word or orig_word in low) and (not dest_word or dest_word in low)
    has_fare = fare_str in low or f"₹{top_route.get('total_fare')}" in low or "rs" in low
    return has_endpoints and has_fare


def _format_grounded_route_reply(
    orig: Stop, dest: Stop, top_route: dict, itinerary_preview: dict, lower_msg: str
) -> str:
    """Formats a 100% database-grounded, schedule-aware itinerary reply."""
    kochi1 = top_route.get("kochi1_card_fare", round(top_route["total_fare"] * 0.8))
    modes_str = ", ".join(m.replace("_", " ").title() for m in top_route.get("modes", []))
    dep_t = top_route.get("departure_time", "--")
    arr_t = top_route.get("arrival_time", "--")
    wait_m = top_route.get("total_wait_min", 0)
    opts_cnt = len((itinerary_preview or {}).get("options", []))

    if any(k in lower_msg for k in ("cost", "fare", "price", "how much", "kochi1")):
        return (
            f"For **{orig.name} → {dest.name}** ({top_route['title']}):\n\n"
            f"• **Standard Cash Fare**: ₹{top_route['total_fare']}\n"
            f"• **Kochi1 Smart Card (20% off)**: ₹{kochi1}\n"
            f"• **Distance & Time**: {top_route['total_distance_km']} km • ~{top_route['total_duration_min']} min ({dep_t} → {arr_t})\n"
            f"• **Options Found**: {opts_cnt} route alternatives mapped on screen."
        )

    if any(k in lower_msg for k in ("how long", "duration", "time", "take", "when", "schedule")):
        return (
            f"The **{top_route['title']}** from **{orig.name}** to **{dest.name}** runs:\n\n"
            f"• **Next Departure**: {dep_t} → **Arrival**: {arr_t}\n"
            f"• **Travel Time**: ~{top_route['total_duration_min']} min (+{wait_m}m transfer wait) across {top_route['total_distance_km']} km\n"
            f"• **Modes & Fare**: {modes_str} • ₹{top_route['total_fare']} (Kochi1: ₹{kochi1})"
        )

    step_lines = "\n".join(
        f"{l['step']}. **{l['mode'].replace('_', ' ').title()}**: {l['instruction']} "
        f"({l.get('departure_time', '--')} → {l.get('arrival_time', '--')}"
        + (f", Ride {l['duration_min']}m" if l.get("duration_min") else "")
        + (f", Wait {l['wait_min']}m" if l.get("wait_min") else "")
        + (f", ₹{l['fare']}" if l.get("fare", 0) > 0 else "")
        + ")"
        for l in top_route.get("legs", [])[:10]
    )
    return (
        f"Here is the **{top_route['title']}** from **{orig.name}** to **{dest.name}**:\n\n"
        f"• **Schedule**: {dep_t} → {arr_t} (~{top_route['total_duration_min']} min ride, {wait_m}m wait, {top_route['total_distance_km']} km)\n"
        f"• **Fare**: ₹{top_route['total_fare']} (Kochi1 Card: ₹{kochi1})\n\n"
        f"{step_lines}\n\n"
        f"I've mapped **{opts_cnt} option(s)** on your map — ask *\"make it cheaper\"*, *\"bus only\"*, or *\"at 09:00\"* to refine!"
    )


class ChatTurn(BaseModel):
    role: str
    text: str


class AIChatRequest(BaseModel):
    message: str
    history: List[ChatTurn] = []
    current_origin_id: Optional[str] = None
    current_destination_id: Optional[str] = None
    current_origin_name: Optional[str] = None
    current_destination_name: Optional[str] = None


class AIChatResponse(BaseModel):
    reply: str
    suggested_origin: Optional[str] = None
    suggested_destination: Optional[str] = None
    itinerary_preview: Optional[dict] = None
    ai_mode: str = "local"


_STOP_ALIASES = {
    "infopark": "BUS_INFOPARK_P1",
    "infopark phase 1": "BUS_INFOPARK_P1",
    "infopark phase 2": "BUS_INFOPARK_P2",
    "rajagiri": "BUS_RAJAGIRI",
    "rset": "BUS_RAJAGIRI",
    "cusat": "BUS_CUSAT",
    "kakkanad": "BUS_CIVIL_STN",
    "civil station": "BUS_CIVIL_STN",
    "edappally": "KMRL_EDAP",
    "edapally": "KMRL_EDAP",
    "vypeen": "WM_S5",
    "vypin": "WM_S5",
    "fort kochi": "WM_S8",
    "high court": "WM_S7",
    "shipyard": "BUS_SHIPYARD",
    "medical college": "BUS_MED_COLL",
    "jln": "KMRL_JLSD",
    "oberon": "BUS_OBERON",
    "naval base": "BUS_NAVAL_BASE",
    "startup mission": "BUS_STARTUP",
    "bharat mata": "BUS_BMC",
    "ernakulam south": "KMRL_ERSH",
    "maharajas": "KMRL_MACE",
    "menaka": "BUS_MENAKA",
    "hmt": "BUS_HMT",
    "toshiba": "BUS_TOSHIBA",
    "vallathol": "BUS_VALLATHOL",
}


def _extract_stops(text: str, stops: List[Stop]) -> List[Stop]:
    """Extracts mentioned transit stops ordered by appearance in text, prioritizing hubs & aliases."""
    msg = (text or "").lower()
    if not msg:
        return []
    stop_by_id = {s.id: s for s in stops}
    agency_priority = {"KMRL": 0, "KWML": 1, "FeederBus": 2, "Kochi city boat": 3}
    matches = []

    for alias, sid in _STOP_ALIASES.items():
        if sid in stop_by_id:
            m = re.search(rf"\b{re.escape(alias)}\b", msg)
            if m:
                s = stop_by_id[sid]
                matches.append((m.start(), -len(alias), agency_priority.get(s.agency, 4), s))

    for s in stops:
        clean_name = (
            s.name.lower()
            .replace(" metro", "")
            .replace(" water metro", "")
            .replace(" feeder bus stop", "")
            .replace(" feeder stop", "")
            .replace(" bus stop", "")
            .strip()
        )
        candidates = [s.name.lower(), clean_name]
        for sep in ("/", "("):
            if sep in clean_name:
                candidates.append(clean_name.split(sep)[0].strip())
        for candidate in candidates:
            if len(candidate) < 3:
                continue
            m = re.search(rf"\b{re.escape(candidate)}\b", msg)
            if m:
                matches.append((m.start(), -len(candidate), agency_priority.get(s.agency, 4), s))

    matches.sort(key=lambda item: (item[0], item[1], item[2]))
    detected: List[Stop] = []
    seen_ids = set()
    seen_names = set()
    for _, _, _, s in matches:
        clean_name = (
            s.name.lower()
            .replace(" metro", "")
            .replace(" water metro", "")
            .replace(" bus stop", "")
            .strip()
        )
        if s.id not in seen_ids and clean_name not in seen_names:
            detected.append(s)
            seen_ids.add(s.id)
            seen_names.add(clean_name)
    return detected


def _extract_departure_time(text: str) -> Optional[str]:
    """Parses optional clock time like 'at 08:30' or '5:30 pm' into 24h 'HH:MM'."""
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text, re.IGNORECASE)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2) or 0)
        ampm = m.group(3).lower()
        if 1 <= hh <= 12 and 0 <= mm <= 59:
            if ampm == "pm" and hh != 12:
                hh += 12
            elif ampm == "am" and hh == 12:
                hh = 0
            return f"{hh:02d}:{mm:02d}"
    m24 = re.search(r"\b(?:at|around|after|depart(?:ing)?)\s+([01]?\d|2[0-3]):([0-5]\d)\b", text, re.IGNORECASE)
    if m24:
        return f"{int(m24.group(1)):02d}:{int(m24.group(2)):02d}"
    return None


def _detect_preference_and_mode(msg: str) -> Tuple[str, Optional[str]]:
    """Detects route optimization preference and optional mode filter from natural text."""
    pref = "fastest"
    if any(k in msg for k in ("cheap", "cheaper", "budget", "lowest fare", "low cost", "less money")):
        pref = "cheapest"
    elif any(k in msg for k in ("green", "eco", "carbon", "co2", "environment")):
        pref = "greenest"
    elif any(k in msg for k in ("fewest", "least transfer", "minimum transfer", "less transfer", "direct")):
        pref = "least_transfers"

    mode_pref = None
    if any(k in msg for k in ("bus only", "by bus", "only bus", "via bus")):
        mode_pref = "bus_only"
    elif any(k in msg for k in ("by metro", "via metro", "use metro", "take metro")):
        mode_pref = "metro_priority"
    elif any(k in msg for k in ("water metro", "by ferry", "by boat", "city boat", "water taxi", "ro-ro", "roro")):
        mode_pref = "water_metro_priority"
    return pref, mode_pref


def _resolve_context_pair(
    req: AIChatRequest, stops: List[Stop], detected_now: List[Stop]
) -> Tuple[Optional[Stop], Optional[Stop], bool]:
    """Resolves origin & destination using current message, prior history, and active UI route."""
    stop_by_id = {s.id: s for s in stops}
    if len(detected_now) >= 2:
        return detected_now[0], detected_now[1], True

    # Find most recent stop pair in conversation history
    hist_orig, hist_dest = None, None
    for turn in reversed(req.history):
        found = _extract_stops(turn.text, stops)
        if len(found) >= 2:
            hist_orig, hist_dest = found[0], found[1]
            break

    ui_orig = stop_by_id.get(req.current_origin_id) if req.current_origin_id else None
    ui_dest = stop_by_id.get(req.current_destination_id) if req.current_destination_id else None

    base_orig = hist_orig or ui_orig
    base_dest = hist_dest or ui_dest

    msg = req.message.lower()
    if len(detected_now) == 1:
        single = detected_now[0]
        # Follow-up swap like "instead go to Infopark" or "from Rajagiri"
        if any(k in msg for k in ("instead", "to ", "go to", "reach", "destination")) and base_orig and base_orig.id != single.id:
            return base_orig, single, True
        if any(k in msg for k in ("from ", "start at", "starting")) and base_dest and base_dest.id != single.id:
            return single, base_dest, True
        return None, None, False

    # 0 stops in message: check if user is refining/asking about current/previous route
    is_followup = any(
        k in msg
        for k in (
            "cheap", "cheaper", "fast", "faster", "green", "eco", "fewest", "transfer",
            "bus", "metro", "boat", "ferry", "cost", "fare", "price", "time", "long",
            "duration", "distance", "step", "how many", "which", "option", "alternative",
            "co2", "card", "kochi1", "this route", "that route"
        )
    )
    if is_followup and base_orig and base_dest and base_orig.id != base_dest.id:
        return base_orig, base_dest, True

    return None, None, False


@router.post("/chat", response_model=AIChatResponse)
def ai_chat(req: AIChatRequest, db: Session = Depends(get_db)):
    """
    Conversational AI Travel & Help Assistant Endpoint.
    Supports multi-turn history, route follow-ups, Gemini LLM (when GEMINI_API_KEY is set),
    and a full conversational local fallback over Greater Kochi transit data.
    """
    user_msg = req.message.strip()
    lower_msg = user_msg.lower()
    stops = db.query(Stop).all()

    detected_now = _extract_stops(user_msg, stops)
    pref, mode_pref = _detect_preference_and_mode(lower_msg)
    dep_time = _extract_departure_time(user_msg)
    if not dep_time:
        for turn in reversed(req.history):
            if turn.role == "user":
                dep_time = _extract_departure_time(turn.text)
                if dep_time:
                    break
    orig, dest, should_route = _resolve_context_pair(req, stops, detected_now)

    suggested_orig = None
    suggested_dest = None
    itinerary_preview = None
    top_route = None

    if should_route and orig and dest:
        router_instance = MultimodalRouter(db)
        options = router_instance.find_all_routes(orig.id, dest.id, preference=pref, departure_time=dep_time)
        if options:
            if mode_pref:
                target_mode = {
                    "bus_only": "bus",
                    "metro_priority": "metro",
                    "water_metro_priority": "water_metro",
                    "city_boat_priority": "city_boat",
                }.get(mode_pref)
                matched_opt = next((o for o in options if o.get("preference_type") == mode_pref), None)
                if not matched_opt and mode_pref == "bus_only":
                    matched_opt = next((o for o in options if set(o.get("modes", [])) <= {"bus", "walk"}), None)
                elif not matched_opt and target_mode:
                    matched_opt = next((o for o in options if target_mode in o.get("modes", [])), None)
                if matched_opt:
                    options = [matched_opt] + [o for o in options if o is not matched_opt]
            top_route = options[0]
            itinerary_preview = dict(top_route)
            itinerary_preview["options"] = options
            suggested_orig = orig.id
            suggested_dest = dest.id

    # Return exact 100% database-grounded route/fare/schedule reply for calculated trips
    # unless the user is asking an open comparison/recommendation question.
    is_open_route_question = any(
        k in lower_msg for k in ("why", "compare", "recommend", "better", "worth", "explain")
    )
    if top_route and orig and dest and not is_open_route_question:
        return AIChatResponse(
            reply=_format_grounded_route_reply(orig, dest, top_route, itinerary_preview, lower_msg),
            suggested_origin=suggested_orig,
            suggested_destination=suggested_dest,
            itinerary_preview=itinerary_preview,
            ai_mode="grounded-transit",
        )

    gemini_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    sys_prompt = _build_system_context(req, orig, dest, top_route, itinerary_preview)

    # 1. Use Google Gemini LLM when GEMINI_API_KEY is configured
    if gemini_key:
        try:
            from google import genai
            client = genai.Client(api_key=gemini_key)
            history_lines = []
            for t in req.history[-8:]:
                speaker = "User" if t.role == "user" else "Assistant"
                history_lines.append(f"{speaker}: {t.text}")
            history_block = "\n".join(history_lines)

            prompt = (
                f"{sys_prompt}"
                + (f"\n\nRecent conversation:\n{history_block}" if history_block else "")
                + f"\n\nUser: {user_msg}\nAssistant:"
            )
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
            )
            gem_text = (response.text or "").strip()
            if top_route and not _is_reply_grounded(gem_text, top_route):
                gem_text = _format_grounded_route_reply(orig, dest, top_route, itinerary_preview, lower_msg)
            return AIChatResponse(
                reply=gem_text,
                suggested_origin=suggested_orig,
                suggested_destination=suggested_dest,
                itinerary_preview=itinerary_preview,
                ai_mode="gemini",
            )
        except Exception:
            pass

    # 2. Use Local Hugging Face Qwen2.5-1.5B-Instruct GGUF model via llama-server
    chat_messages = [{"role": "system", "content": sys_prompt}]
    for t in req.history[-6:]:
        role = "user" if t.role == "user" else "assistant"
        chat_messages.append({"role": role, "content": t.text})
    chat_messages.append({"role": "user", "content": user_msg})

    reply_text = _call_local_llm(chat_messages, temperature=0.1 if top_route else 0.35)
    if reply_text:
        mode_tag = "qwen-1.5b-local"
        if top_route and not _is_reply_grounded(reply_text, top_route):
            reply_text = _format_grounded_route_reply(orig, dest, top_route, itinerary_preview, lower_msg)
            mode_tag = "qwen-1.5b-grounded"
        return AIChatResponse(
            reply=reply_text,
            suggested_origin=suggested_orig,
            suggested_destination=suggested_dest,
            itinerary_preview=itinerary_preview,
            ai_mode=mode_tag,
        )

    # Conversational Local Assistant (when GEMINI_API_KEY is not set)
    if top_route and orig and dest:
        reply = _format_grounded_route_reply(orig, dest, top_route, itinerary_preview, lower_msg)
        return AIChatResponse(
            reply=reply,
            suggested_origin=suggested_orig,
            suggested_destination=suggested_dest,
            itinerary_preview=itinerary_preview,
            ai_mode="local",
        )

    # Single-stop inspection (e.g., "tell me about Rajagiri" or "routes at Vyttila")
    if len(detected_now) == 1:
        s = detected_now[0]
        conn_edges = db.query(Edge).filter(Edge.from_stop_id == s.id, Edge.route_id.isnot(None)).all()
        route_ids = list({e.route_id for e in conn_edges if e.route_id})
        routes = db.query(Route).filter(Route.id.in_(route_ids)).limit(6).all() if route_ids else []
        route_lines = "\n".join(f"• **{r.short_name}** ({r.mode.replace('_', ' ').title()})" for r in routes)
        reply = (
            f"**{s.name}** ({s.agency} • {s.mode.replace('_', ' ').title()}):\n\n"
            + (f"Connected transit lines:\n{route_lines}\n\n" if route_lines else "")
            + f"Where would you like to go from or to **{s.name}**? Just tell me the other stop!"
        )
        return AIChatResponse(reply=reply, ai_mode="local")

    # Natural greetings & conversational small talk
    if re.search(r"\b(hi|hello|hey|hai|good morning|good afternoon|good evening)\b", lower_msg):
        return AIChatResponse(
            reply=(
                "Hey there! 👋 I'm doing great and ready to help you travel around Greater Kochi. "
                "Tell me where you want to go (like *\"Rajagiri to Fort Kochi\"*), or ask me anything about buses, Metro, Water Metro, fares, or live tracking!"
            ),
            ai_mode="local",
        )

    if any(k in lower_msg for k in ("how are you", "how r u", "whats up", "what's up")):
        return AIChatResponse(
            reply=(
                f"I'm running smoothly and tracking **{len(stops)} stops** across Greater Kochi! 😊 "
                "Where are you heading today?"
            ),
            ai_mode="local",
        )

    if any(k in lower_msg for k in ("thank", "thanks", "ty", "awesome", "great", "cool", "nice", "perfect")):
        return AIChatResponse(
            reply="You're welcome! Let me know if you want to check another route, compare fares, or start live navigation. 🚀",
            ai_mode="local",
        )

    if any(k in lower_msg for k in ("who are you", "what can you do", "help", "features", "how to use")):
        return AIChatResponse(
            reply=(
                "I'm your **smartRoute AI Assistant**! Here is what we can do together:\n\n"
                "• **Plan multimodal trips**: Ask *\"How to go from Aluva to Infopark?\"* and follow up with *\"make it cheaper\"* or *\"by bus only\"*.\n"
                "• **Explore stops & modes**: Ask *\"What routes pass through Vyttila?\"* or *\"What modes are available?\"*.\n"
                "• **App guidance**: Ask about **Live Vehicles**, **📍 My Location**, **Map Click**, or **Start Live Navigation**."
            ),
            ai_mode="local",
        )

    if any(k in lower_msg for k in ("mode", "available", "bus", "metro", "boat", "ferry")):
        return AIChatResponse(
            reply=(
                "**Available Transit Modes in smartRoute:**\n\n"
                "• **Kochi Metro** (25 stations, Blue Line)\n"
                "• **Water Metro** (13 jetties, 5 routes, Teal Line)\n"
                "• **Feeder Buses** (36 stops across 5 routes, Orange Line)\n"
                "• **Walking Interchanges** (auto-linked within 500m)\n\n"
                "Want me to plan a route using any of these?"
            ),
            ai_mode="local",
        )

    if any(k in lower_msg for k in ("live", "track", "gps", "navigation", "my location")):
        return AIChatResponse(
            reply=(
                "**Live Tracking & Navigation Guide:**\n\n"
                "• **My Location as Origin**: Click **📍 My Location** next to Origin.\n"
                "• **Live Vehicles**: Toggle **Live Vehicles** at the top-left of the map to watch moving buses, Metro trains, and boats.\n"
                "• **Turn-by-Turn Navigation**: Plan any route and click **🧭 Start Live Navigation** on a route card!"
            ),
            ai_mode="local",
        )

    if any(k in lower_msg for k in ("kochi1", "card", "fare", "discount", "price", "co2", "eco")):
        return AIChatResponse(
            reply=(
                "**Fares & Eco Savings:**\n\n"
                "• **Kochi1 Smart Card**: Automatically applies a **20% discount** on total transit fare.\n"
                "• **Cheapest Option**: Ask me *\"cheapest route from X to Y\"* or click **💰 Cheapest**.\n"
                "• **CO₂ Saved**: Estimates carbon avoided vs. a private car (~0.12 kg/km)."
            ),
            ai_mode="local",
        )

    return AIChatResponse(
        reply=(
            "I'm here to help with anything around **smartRoute & Greater Kochi transit**! "
            "Try asking me:\n"
            "• *\"How do I go from Rajagiri to Fort Kochi?\"*\n"
            "• *\"What buses or ferries pass through Vyttila?\"*\n"
            "• *\"Make it cheaper\"* (after planning a route)\n\n"
            "*(Tip: Add a `GEMINI_API_KEY` in `.env` if you also want open-ended general-knowledge chat powered by Gemini 2.5 Flash.)*"
        ),
        ai_mode="local",
    )
