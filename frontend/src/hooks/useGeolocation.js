import { useState, useRef, useEffect, useCallback } from "react";

const GEO_OPTIONS = {
  enableHighAccuracy: true,
  timeout: 10000,
  maximumAge: 5000
};

function formatGeoError(err) {
  if (!err) return "Unable to retrieve your current location.";
  if (err.code === 1) {
    return "Location permission denied. Please enable location access in your browser settings.";
  }
  if (err.code === 2) {
    return "Location unavailable. Please check your device GPS or network connection.";
  }
  if (err.code === 3) {
    return "Location request timed out. Please try again.";
  }
  return err.message || "Unable to retrieve your current location.";
}

export default function useGeolocation() {
  const [position, setPosition] = useState(null); // { lat, lon, accuracy, timestamp }
  const [isLoading, setIsLoading] = useState(false);
  const [isTracking, setIsTracking] = useState(false);
  const [error, setError] = useState(null);
  const watchIdRef = useRef(null);

  const stopTracking = useCallback(() => {
    if (watchIdRef.current !== null && typeof navigator !== "undefined" && navigator.geolocation) {
      navigator.geolocation.clearWatch(watchIdRef.current);
      watchIdRef.current = null;
    }
    setIsTracking(false);
    setIsLoading(false);
  }, []);

  const getCurrentLocation = useCallback(() => {
    return new Promise((resolve, reject) => {
      if (typeof navigator === "undefined" || !navigator.geolocation) {
        const msg = "Geolocation is not supported by your browser.";
        setError(msg);
        reject(new Error(msg));
        return;
      }

      setIsLoading(true);
      setError(null);

      navigator.geolocation.getCurrentPosition(
        (pos) => {
          const next = {
            lat: pos.coords.latitude,
            lon: pos.coords.longitude,
            accuracy: pos.coords.accuracy,
            timestamp: pos.timestamp || Date.now()
          };
          setPosition(next);
          setIsLoading(false);
          resolve(next);
        },
        (err) => {
          const msg = formatGeoError(err);
          setError(msg);
          setIsLoading(false);
          reject(new Error(msg));
        },
        GEO_OPTIONS
      );
    });
  }, []);

  const startTracking = useCallback(() => {
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setError("Geolocation is not supported by your browser.");
      return;
    }
    if (watchIdRef.current !== null) return;

    setIsLoading(true);
    setIsTracking(true);
    setError(null);

    // Get an immediate fix first, then track continuously
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setPosition({
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          accuracy: pos.coords.accuracy,
          timestamp: pos.timestamp || Date.now()
        });
        setIsLoading(false);
      },
      () => {},
      GEO_OPTIONS
    );

    watchIdRef.current = navigator.geolocation.watchPosition(
      (pos) => {
        setPosition({
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          accuracy: pos.coords.accuracy,
          timestamp: pos.timestamp || Date.now()
        });
        setIsLoading(false);
        setError(null);
      },
      (err) => {
        setError(formatGeoError(err));
        setIsLoading(false);
      },
      GEO_OPTIONS
    );
  }, []);

  // Ensure watchPosition is always cleaned up when component unmounts
  useEffect(() => {
    return () => {
      if (watchIdRef.current !== null && typeof navigator !== "undefined" && navigator.geolocation) {
        navigator.geolocation.clearWatch(watchIdRef.current);
        watchIdRef.current = null;
      }
    };
  }, []);

  return {
    position,
    isLoading,
    isTracking,
    error,
    clearError: () => setError(null),
    getCurrentLocation,
    startTracking,
    stopTracking
  };
}
