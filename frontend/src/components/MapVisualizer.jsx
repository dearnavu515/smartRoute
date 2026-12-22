import React, { useEffect, useRef, useState } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { reverseGeocode, searchLocation } from "../services/api";

const MAP_TILES = {
  google_streets: {
    url: "https://mt1.google.com/vt/lyrs=m&x={x}&y={y}&z={z}",
    attribution: "&copy; Google Maps",
    label: "Google Streets"
  },
  google_hybrid: {
    url: "https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
    attribution: "&copy; Google Maps",
    label: "Google Satellite/Hybrid"
  },
  google_terrain: {
    url: "https://mt1.google.com/vt/lyrs=p&x={x}&y={y}&z={z}",
    attribution: "&copy; Google Maps",
    label: "Google Terrain"
  },
  osm: {
    url: "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    label: "OpenStreetMap"
  }
};

export default function MapVisualizer({
  networkData,
  activeRoute,
  origin,
  destination,
  pickingMode,
  onSelectPoint,
  onCancelPickingMode,
  userLocation,
  gpsLoading = false,
  gpsTracking = false,
  gpsError = null,
  onStartLiveTracking,
  onStopLiveTracking,
  onClearGpsError
}) {
  const mapRef = useRef(null);
  const leafletMap = useRef(null);
  const tileLayerRef = useRef(null);
  const networkLayerRef = useRef(null);
  const routeLayerRef = useRef(null);
  const markersLayerRef = useRef(null);
  const userLocationLayerRef = useRef(null);
  const userMarkerRef = useRef(null);
  const userCircleRef = useRef(null);
  const centeredOnTrackingRef = useRef(false);

  const [mapType, setMapType] = useState("google_streets");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResults, setSearchResults] = useState([]);
  const [isSearching, setIsSearching] = useState(false);

  // Initialize Leaflet Map
  useEffect(() => {
    if (!leafletMap.current && mapRef.current) {
      const map = L.map(mapRef.current, { zoomControl: false }).setView([10.015, 76.32], 12);
      L.control.zoom({ position: "topright" }).addTo(map);

      tileLayerRef.current = L.tileLayer(MAP_TILES.google_streets.url, {
        attribution: MAP_TILES.google_streets.attribution,
        maxZoom: 20
      }).addTo(map);

      networkLayerRef.current = L.layerGroup().addTo(map);
      routeLayerRef.current = L.layerGroup().addTo(map);
      markersLayerRef.current = L.layerGroup().addTo(map);
      userLocationLayerRef.current = L.layerGroup().addTo(map);

      leafletMap.current = map;
    }
  }, []);

  // Handle Map Tile Type Switch
  useEffect(() => {
    if (!leafletMap.current || !tileLayerRef.current) return;
    const tileConfig = MAP_TILES[mapType] || MAP_TILES.google_streets;
    leafletMap.current.removeLayer(tileLayerRef.current);
    tileLayerRef.current = L.tileLayer(tileConfig.url, {
      attribution: tileConfig.attribution,
      maxZoom: 20
    }).addTo(leafletMap.current);
  }, [mapType]);

  // Handle ESC key to cancel picking mode
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key === "Escape" && pickingMode) {
        onCancelPickingMode?.();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [pickingMode, onCancelPickingMode]);

  // Update distinct blue user GPS marker in-place (without recreating marker or re-rendering map)
  useEffect(() => {
    const map = leafletMap.current;
    const layer = userLocationLayerRef.current;
    if (!map || !layer) return;

    if (!userLocation) {
      layer.clearLayers();
      userMarkerRef.current = null;
      userCircleRef.current = null;
      centeredOnTrackingRef.current = false;
      return;
    }

    const { lat, lon, accuracy, timestamp } = userLocation;
    const popupHtml = `<b>Your Current Location</b><br/><span style="font-family:monospace;font-size:11px;">${lat.toFixed(5)}, ${lon.toFixed(5)}</span><br/><span style="font-size:10px;color:#64748b;">±${Math.round(accuracy || 0)}m • ${new Date(timestamp || Date.now()).toLocaleTimeString()}</span>`;

    if (!userMarkerRef.current) {
      const blueIcon = L.divIcon({
        className: "",
        html: `<div style="position:relative;width:22px;height:22px;display:flex;align-items:center;justify-content:center;"><div style="position:absolute;width:22px;height:22px;border-radius:50%;background:rgba(37,99,235,0.28);animation:ping 1.5s infinite;"></div><div style="width:14px;height:14px;border-radius:50%;background:#2563eb;border:3px solid white;box-shadow:0 2px 6px rgba(0,0,0,0.35);"></div></div>`,
        iconSize: [22, 22],
        iconAnchor: [11, 11]
      });
      userMarkerRef.current = L.marker([lat, lon], { icon: blueIcon }).addTo(layer).bindPopup(popupHtml);
      userCircleRef.current = L.circle([lat, lon], {
        radius: Math.min(accuracy || 30, 150),
        color: "#2563eb",
        fillColor: "#60a5fa",
        fillOpacity: 0.16,
        weight: 1
      }).addTo(layer);
    } else {
      userMarkerRef.current.setLatLng([lat, lon]);
      userMarkerRef.current.setPopupContent(popupHtml);
      userCircleRef.current?.setLatLng([lat, lon]);
      userCircleRef.current?.setRadius(Math.min(accuracy || 30, 150));
    }

    if (gpsTracking && !centeredOnTrackingRef.current) {
      map.setView([lat, lon], Math.max(map.getZoom(), 15));
      centeredOnTrackingRef.current = true;
    }
    if (!gpsTracking) {
      centeredOnTrackingRef.current = false;
    }
  }, [userLocation, gpsTracking]);

  // Map Click Listener (Arbitrary Point Selection or Picking Mode)
  useEffect(() => {
    const map = leafletMap.current;
    if (!map) return;

    const handleMapClick = async (e) => {
      const { lat, lng } = e.latlng;

      if (pickingMode === "origin" || pickingMode === "destination") {
        const placeName = await reverseGeocode(lat, lng);
        onSelectPoint(pickingMode, {
          id: `POINT_${lat.toFixed(4)}_${lng.toFixed(4)}`,
          name: placeName,
          lat,
          lon: lng
        });
      } else {
        // General map click popup allowing set start / set end
        const tempPopup = L.popup()
          .setLatLng([lat, lng])
          .setContent(`
            <div style="font-family:sans-serif;padding:4px;text-align:center;min-width:180px;">
              <div style="font-weight:700;font-size:13px;color:#0f172a;margin-bottom:2px;">📍 Picked Map Point</div>
              <div style="font-size:11px;color:#64748b;margin-bottom:8px;font-family:monospace;">${lat.toFixed(4)}, ${lng.toFixed(4)}</div>
              <div style="display:flex;gap:6px;justify-content:center;">
                <button id="pop-click-start" style="background:#059669;color:white;border:none;padding:5px 10px;border-radius:6px;font-size:11px;font-weight:600;cursor:pointer;">
                  🚀 Set Start
                </button>
                <button id="pop-click-dest" style="background:#dc2626;color:white;border:none;padding:5px 10px;border-radius:6px;font-size:11px;font-weight:600;cursor:pointer;">
                  🏁 Set End
                </button>
              </div>
            </div>
          `)
          .openOn(map);

        setTimeout(() => {
          document.getElementById("pop-click-start")?.addEventListener("click", async () => {
            map.closePopup();
            const placeName = await reverseGeocode(lat, lng);
            onSelectPoint("origin", { id: `POINT_${lat.toFixed(4)}_${lng.toFixed(4)}`, name: placeName, lat, lon: lng });
          });
          document.getElementById("pop-click-dest")?.addEventListener("click", async () => {
            map.closePopup();
            const placeName = await reverseGeocode(lat, lng);
            onSelectPoint("destination", { id: `POINT_${lat.toFixed(4)}_${lng.toFixed(4)}`, name: placeName, lat, lon: lng });
          });
        }, 100);
      }
    };

    map.on("click", handleMapClick);
    return () => {
      map.off("click", handleMapClick);
    };
  }, [pickingMode, onSelectPoint]);

  // Keep map clean on initial load (no lines, no dots)
  useEffect(() => {
    if (!leafletMap.current || !networkLayerRef.current) return;
    networkLayerRef.current.clearLayers();
  }, [networkData]);

  // Update Origin & Destination Custom Pin Markers
  useEffect(() => {
    if (!leafletMap.current || !markersLayerRef.current) return;
    markersLayerRef.current.clearLayers();

    // Origin Marker
    if (origin?.lat && origin?.lon) {
      const startHtml = `
        <div style="position:relative;display:flex;align-items:center;justify-content:center;">
          <div style="position:absolute;width:44px;height:44px;border-radius:50%;background:rgba(5,150,105,0.3);animation:ping 1.5s cubic-bezier(0,0,0.2,1) infinite;"></div>
          <div style="background:#059669;color:white;border-radius:50%;border:2px solid white;width:36px;height:36px;display:flex;align-items:center;justify-content:center;box-shadow:0 10px 15px -3px rgba(0,0,0,0.4);font-weight:bold;font-size:16px;z-index:2;cursor:grab;">
            🚀
          </div>
        </div>
      `;
      const startIcon = L.divIcon({ className: "", html: startHtml, iconSize: [36, 36], iconAnchor: [18, 18] });
      const origMarker = L.marker([origin.lat, origin.lon], { icon: startIcon, draggable: true }).addTo(
        markersLayerRef.current
      );
      origMarker.bindPopup(`<b>Start Point</b><br/>${origin.name}`);

      origMarker.on("dragend", async (ev) => {
        const newLat = ev.target.getLatLng().lat;
        const newLng = ev.target.getLatLng().lng;
        const newName = await reverseGeocode(newLat, newLng);
        onSelectPoint("origin", { id: `POINT_${newLat.toFixed(4)}_${newLng.toFixed(4)}`, name: newName, lat: newLat, lon: newLng });
      });
    }

    // Destination Marker
    if (destination?.lat && destination?.lon) {
      const destHtml = `
        <div style="position:relative;display:flex;align-items:center;justify-content:center;">
          <div style="position:absolute;width:44px;height:44px;border-radius:50%;background:rgba(220,38,38,0.3);animation:ping 1.5s cubic-bezier(0,0,0.2,1) infinite;"></div>
          <div style="background:#dc2626;color:white;border-radius:50%;border:2px solid white;width:36px;height:36px;display:flex;align-items:center;justify-content:center;box-shadow:0 10px 15px -3px rgba(0,0,0,0.4);font-weight:bold;font-size:16px;z-index:2;cursor:grab;">
            🏁
          </div>
        </div>
      `;
      const destIcon = L.divIcon({ className: "", html: destHtml, iconSize: [36, 36], iconAnchor: [18, 18] });
      const destMarker = L.marker([destination.lat, destination.lon], { icon: destIcon, draggable: true }).addTo(
        markersLayerRef.current
      );
      destMarker.bindPopup(`<b>Destination Point</b><br/>${destination.name}`);

      destMarker.on("dragend", async (ev) => {
        const newLat = ev.target.getLatLng().lat;
        const newLng = ev.target.getLatLng().lng;
        const newName = await reverseGeocode(newLat, newLng);
        onSelectPoint("destination", { id: `POINT_${newLat.toFixed(4)}_${newLng.toFixed(4)}`, name: newName, lat: newLat, lon: newLng });
      });
    }
  }, [origin, destination, onSelectPoint]);

  // Update Route Polyline (Draw continuous mode-colored leg polylines)
  useEffect(() => {
    if (!leafletMap.current || !routeLayerRef.current) return;
    routeLayerRef.current.clearLayers();

    if (activeRoute?.legs && activeRoute.legs.length > 0) {
      let prevEndCoord = null;
      activeRoute.legs.forEach((leg) => {
        const modeColors = {
          metro: "#1d4ed8",        // Blue for Metro
          water_metro: "#0d9488",  // Teal for Water Metro
          bus: "#ea580c",          // Orange for Feeder Bus
          walk: "#64748b"          // Slate for Walk Transfer
        };
        const color = modeColors[leg.mode] || "#2563eb";
        if (leg.geometry && leg.geometry.length > 0) {
          let legGeom = [...leg.geometry];
          if (prevEndCoord) {
            legGeom.unshift(prevEndCoord);
          }
          prevEndCoord = legGeom[legGeom.length - 1];

          L.polyline(legGeom, {
            color: color,
            weight: 7,
            opacity: 0.95,
            lineCap: "round",
            lineJoin: "round"
          }).addTo(routeLayerRef.current);
        }
      });

      if (activeRoute.route_polyline && activeRoute.route_polyline.length > 0) {
        leafletMap.current.fitBounds(L.polyline(activeRoute.route_polyline).getBounds(), { padding: [60, 60] });
      }
    } else if (activeRoute?.route_polyline && activeRoute.route_polyline.length > 0) {
      const poly = L.polyline(activeRoute.route_polyline, {
        color: "#2563eb",
        weight: 7,
        opacity: 0.95,
        lineCap: "round",
        lineJoin: "round"
      }).addTo(routeLayerRef.current);

      leafletMap.current.fitBounds(poly.getBounds(), { padding: [60, 60] });
    }
  }, [activeRoute]);

  // Handle Location Search Submission
  const handleSearchSubmit = async (e) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setIsSearching(true);
    const results = await searchLocation(searchQuery.trim());
    setIsSearching(false);
    setSearchResults(results);
    if (results.length > 0 && leafletMap.current) {
      const first = results[0];
      leafletMap.current.flyTo([first.lat, first.lon], 15);
    }
  };

  const handlePickSearchResult = (item, type) => {
    if (leafletMap.current) {
      leafletMap.current.flyTo([item.lat, item.lon], 15);
    }
    onSelectPoint(type, {
      id: `POINT_${item.lat.toFixed(4)}_${item.lon.toFixed(4)}`,
      name: item.name,
      lat: item.lat,
      lon: item.lon
    });
    setSearchResults([]);
    setSearchQuery("");
  };

  return (
    <div className={`w-full h-full relative ${pickingMode ? "cursor-crosshair" : ""}`}>
      {/* Map Container */}
      <div ref={mapRef} className="w-full h-full z-0" />

      {/* Map Type Switcher Floating Control */}
      <div className="absolute top-4 right-14 z-10 bg-white/90 backdrop-blur-md border border-slate-200 shadow-md rounded-xl p-1 flex gap-1 text-xs">
        {Object.entries(MAP_TILES).map(([key, cfg]) => (
          <button
            key={key}
            onClick={() => setMapType(key)}
            className={`px-2.5 py-1 rounded-lg font-medium transition ${
              mapType === key ? "bg-slate-900 text-white shadow" : "text-slate-600 hover:bg-slate-100"
            }`}
          >
            {cfg.label}
          </button>
        ))}
      </div>

      {/* Map Search Bar Floating Widget */}
      <div className="absolute top-4 left-4 z-10 w-80">
        <form onSubmit={handleSearchSubmit} className="relative shadow-md rounded-xl overflow-hidden bg-white/90 backdrop-blur-md border border-slate-200">
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="🔍 Search any landmark or location..."
            className="w-full text-xs py-2.5 pl-3 pr-16 focus:outline-none bg-transparent"
          />
          <button
            type="submit"
            disabled={isSearching}
            className="absolute right-1 top-1 bottom-1 px-3 bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium rounded-lg transition"
          >
            {isSearching ? "..." : "Search"}
          </button>
        </form>

        {/* Search Results Dropdown */}
        {searchResults.length > 0 && (
          <div className="mt-1 bg-white/95 backdrop-blur-md border border-slate-200 shadow-lg rounded-xl overflow-hidden text-xs max-h-56 overflow-y-auto divide-y divide-slate-100">
            {searchResults.map((r, i) => (
              <div key={i} className="p-2 hover:bg-slate-50 flex items-center justify-between">
                <span className="font-medium text-slate-800 truncate pr-2" title={r.name}>{r.name}</span>
                <div className="flex gap-1 flex-shrink-0">
                  <button
                    onClick={() => handlePickSearchResult(r, "origin")}
                    className="px-2 py-0.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded text-[10px] font-semibold"
                  >
                    Start
                  </button>
                  <button
                    onClick={() => handlePickSearchResult(r, "destination")}
                    className="px-2 py-0.5 bg-red-600 hover:bg-red-700 text-white rounded text-[10px] font-semibold"
                  >
                    End
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Live GPS Tracking Toggle & Coordinates Pill */}
      <div className="absolute bottom-5 left-4 z-10 flex flex-col gap-1.5 max-w-xs">
        <div className="bg-white/95 backdrop-blur-md border border-slate-200 shadow-md rounded-xl p-1 flex items-center gap-1 text-xs w-fit">
          {!gpsTracking ? (
            <button
              type="button"
              onClick={onStartLiveTracking}
              className="px-2.5 py-1 rounded-lg font-semibold bg-blue-600 hover:bg-blue-700 text-white transition"
            >
              {gpsLoading ? "📡 Locating..." : "📍 Start Live Tracking"}
            </button>
          ) : (
            <button
              type="button"
              onClick={onStopLiveTracking}
              className="px-2.5 py-1 rounded-lg font-semibold bg-rose-600 hover:bg-rose-700 text-white transition"
            >
              ⏹ Stop Tracking
            </button>
          )}
        </div>

        {(gpsError || userLocation) && (
          <div className="bg-slate-900/90 backdrop-blur-md text-white px-3 py-2 rounded-xl shadow-lg border border-slate-700 text-[11px] flex items-center justify-between gap-2">
            <div className="min-w-0">
              {gpsError ? (
                <div className="text-rose-300">{gpsError}</div>
              ) : (
                <>
                  <div className="font-bold text-sky-300">
                    {gpsTracking ? "Live GPS Tracking Active" : "Current Location"}
                  </div>
                  <div className="font-mono text-[10px] text-slate-200 truncate">
                    {userLocation.lat.toFixed(5)}, {userLocation.lon.toFixed(5)} • ±{Math.round(userLocation.accuracy || 0)}m
                  </div>
                  <div className="text-[10px] text-slate-400">
                    Updated: {new Date(userLocation.timestamp || Date.now()).toLocaleTimeString()}
                  </div>
                </>
              )}
            </div>
            {gpsError && onClearGpsError && (
              <button type="button" onClick={onClearGpsError} className="text-slate-400 hover:text-white font-bold px-1">✕</button>
            )}
          </div>
        )}
      </div>

      {/* Picking Mode Banner Prompt */}
      {pickingMode && (
        <div className="absolute top-16 left-1/2 -translate-x-1/2 z-20 bg-slate-900/90 backdrop-blur-md text-white px-5 py-2.5 rounded-full shadow-2xl flex items-center gap-3 border border-slate-700 animate-bounce">
          <span className="w-3 h-3 rounded-full bg-blue-400 animate-ping" />
          <span className="text-xs font-semibold tracking-wide">
            {pickingMode === "origin"
              ? "📍 Click anywhere on Google Map to set STARTING POINT"
              : "🏁 Click anywhere on Google Map to set DESTINATION POINT"}
          </span>
          <button
            onClick={onCancelPickingMode}
            className="px-2 py-0.5 bg-slate-700 hover:bg-slate-600 rounded text-[11px] font-medium"
          >
            Cancel (Esc)
          </button>
        </div>
      )}
    </div>
  );
}
