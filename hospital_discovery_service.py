"""
Real-World Hospital Discovery & Geocoding Service for Maatri Suraksha AI.

Discovers verified real-world hospitals, PHCs, CHCs, and maternity/OB-GYN facilities
strictly around the patient's actual coordinates. Never invents facilities, doctors,
bed counts, phone numbers, travel times, or emergency capabilities.

Providers:
1. Google Places API (New v1) when GOOGLE_MAPS_API_KEY / GOOGLE_PLACES_API_KEY is configured.
2. OpenStreetMap Overpass API + Nominatim geocoding when no Google Maps key is set.
"""

import math
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from geopy.distance import geodesic
import requests

import config


DEFAULT_SEARCH_RADIUS_KM = 10.0
MIN_SEARCH_RADIUS_KM = 1.0
MAX_SEARCH_RADIUS_KM = 50.0
CACHE_TTL_SECONDS = 600  # 10 minutes per rounded coordinate & radius bucket
RATE_LIMIT_COOLDOWN_SECONDS = 30
REQUEST_TIMEOUT_SECONDS = 12

_OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
)
_NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
_NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
_HTTP_USER_AGENT = "MaatriSurakshaAI/1.0 (maternal-health-hospital-locator)"

_cache_lock = threading.Lock()
_discovery_cache: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}
_geocode_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_rate_limit_until: Dict[str, float] = {}


def get_google_maps_api_key() -> str:
    """Return configured Google Maps / Places API key from environment without exposing it."""
    config.load_project_env()
    return (
        os.environ.get("GOOGLE_MAPS_API_KEY")
        or os.environ.get("GOOGLE_PLACES_API_KEY")
        or os.environ.get("GMAPS_API_KEY")
        or ""
    ).strip()


def clear_discovery_cache() -> None:
    """Clear in-memory hospital & geocode caches (primarily for testing or manual refresh)."""
    with _cache_lock:
        _discovery_cache.clear()
        _geocode_cache.clear()
        _rate_limit_until.clear()


def _is_valid_lat_lon(lat: Any, lon: Any) -> bool:
    try:
        la, lo = float(lat), float(lon)
        return math.isfinite(la) and math.isfinite(lo) and (-90.0 <= la <= 90.0) and (-180.0 <= lo <= 180.0)
    except (TypeError, ValueError):
        return False


def _build_directions_url(orig_lat: float, orig_lon: float, dest_lat: float, dest_lon: float) -> str:
    params = urlencode({
        "api": "1",
        "origin": f"{orig_lat:.6f},{orig_lon:.6f}",
        "destination": f"{dest_lat:.6f},{dest_lon:.6f}",
    })
    return f"https://www.google.com/maps/dir/?{params}"


def _build_place_url(dest_lat: float, dest_lon: float, place_name: str = "", google_place_id: str = "") -> str:
    if google_place_id:
        params = urlencode({
            "api": "1",
            "query": place_name or f"{dest_lat:.6f},{dest_lon:.6f}",
            "query_place_id": google_place_id,
        })
        return f"https://www.google.com/maps/search/?{params}"
    params = urlencode({
        "api": "1",
        "query": f"{place_name} {dest_lat:.6f},{dest_lon:.6f}".strip() if place_name else f"{dest_lat:.6f},{dest_lon:.6f}",
    })
    return f"https://www.google.com/maps/search/?{params}"


def _classify_facility_category(name: str, tags: Optional[Dict[str, Any]] = None, types: Optional[List[str]] = None) -> str:
    """Derive honest category label strictly from verified name/tags without inventing specialties."""
    low = (name or "").lower()
    tags = tags or {}
    spec = str(tags.get("healthcare:speciality") or "").lower()
    hc = str(tags.get("healthcare") or "").lower()
    op_type = str(tags.get("operator:type") or "").lower()

    if re.search(r"\bphc\b|primary\s+health\s+cent", low):
        return "Primary Health Centre (PHC)"
    if re.search(r"\bchc\b|community\s+health\s+cent", low):
        return "Community Health Centre (CHC)"
    if any(k in low for k in ("maternity", "obstetric", "gynaec", "gynec", "obg", "women & child", "mother", "antenatal")) or hc == "birthing_centre" or any(k in spec for k in ("gynaec", "obstetric", "maternity")):
        return "Maternity / OB-GYN Hospital"
    if op_type in {"government", "public"} or any(k in low for k in ("government hospital", "govt hospital", "district hospital", "area hospital", "general hospital", "civil hospital")):
        return "Government Hospital"
    if tags.get("amenity") == "clinic" or hc == "clinic" or (types and "clinic" in types and "hospital" not in types):
        return "Medical Clinic / Health Centre"
    return "Hospital"


def _matches_filter(hospital: Dict[str, Any], facility_filter: str) -> bool:
    if not facility_filter or facility_filter == "All":
        return True
    cat = (hospital.get("category") or "").lower()
    name = (hospital.get("name") or "").lower()
    text = f"{cat} {name}"
    if facility_filter == "Government / PHC / CHC":
        return any(k in text for k in ("government", "govt", "phc", "chc", "primary health", "community health", "district", "civil", "area hospital"))
    if facility_filter == "Maternity / OB-GYN":
        return any(k in text for k in ("maternity", "obstetric", "gynaec", "gynec", "obg", "women", "mother", "birthing"))
    return True


def _format_osm_address(tags: Dict[str, Any]) -> str:
    if tags.get("addr:full"):
        return str(tags["addr:full"]).strip()
    parts = [
        tags.get("addr:housenumber"),
        tags.get("addr:street") or tags.get("addr:road"),
        tags.get("addr:suburb") or tags.get("addr:neighbourhood") or tags.get("addr:locality"),
        tags.get("addr:city") or tags.get("addr:town") or tags.get("addr:village"),
        tags.get("addr:district") or tags.get("addr:state"),
        tags.get("addr:postcode"),
    ]
    cleaned = [str(p).strip() for p in parts if p and str(p).strip()]
    return ", ".join(cleaned) if cleaned else "Not available"


def _normalize_google_place(place: Dict[str, Any], user_lat: float, user_lon: float) -> Optional[Dict[str, Any]]:
    loc = place.get("location") or {}
    p_lat = loc.get("latitude")
    p_lon = loc.get("longitude")
    if not _is_valid_lat_lon(p_lat, p_lon):
        return None
    p_lat, p_lon = float(p_lat), float(p_lon)

    disp = place.get("displayName")
    name = (disp.get("text") if isinstance(disp, dict) else str(disp or "")).strip()
    if not name:
        return None

    dist_km = round(geodesic((user_lat, user_lon), (p_lat, p_lon)).km, 2)
    address = str(place.get("formattedAddress") or "").strip() or "Not available"
    phone = str(place.get("nationalPhoneNumber") or place.get("internationalPhoneNumber") or "").strip() or "Not available"

    hours_obj = place.get("currentOpeningHours") or place.get("regularOpeningHours") or {}
    weekday_desc = hours_obj.get("weekdayDescriptions") if isinstance(hours_obj, dict) else None
    open_now = hours_obj.get("openNow") if isinstance(hours_obj, dict) else None
    if isinstance(weekday_desc, list) and weekday_desc:
        prefix = "Open now • " if open_now is True else ("Closed now • " if open_now is False else "")
        hours = prefix + "; ".join(str(x) for x in weekday_desc[:2])
    elif open_now is True:
        hours = "Open now (full schedule not listed)"
    elif open_now is False:
        hours = "Currently closed (full schedule not listed)"
    else:
        hours = "Not available"

    raw_id = str(place.get("id") or "")
    place_url = str(place.get("googleMapsUri") or "").strip() or _build_place_url(p_lat, p_lon, name, raw_id)
    types = list(place.get("types") or [])

    rating_val = place.get("rating")
    rating_count = place.get("userRatingCount")

    return {
        "place_id": raw_id or f"g_{p_lat:.5f}_{p_lon:.5f}",
        "name": name,
        "category": _classify_facility_category(name, types=types),
        "address": address,
        "lat": p_lat,
        "lon": p_lon,
        "distance_km": dist_km,
        "phone": phone,
        "rating": float(rating_val) if rating_val is not None else None,
        "user_ratings_total": int(rating_count) if rating_count is not None else None,
        "operating_hours": hours,
        "emergency_verified": None,  # Google Places does not guarantee verified obstetric emergency status
        "google_maps_directions_url": _build_directions_url(user_lat, user_lon, p_lat, p_lon),
        "google_maps_place_url": place_url,
        "source": "google_places",
        "attribution": "Powered by Google Maps Places API",
    }


def _fetch_google_places(lat: float, lon: float, radius_km: float, api_key: str) -> Dict[str, Any]:
    """Query Google Places API (New v1) for nearby hospitals, PHCs, CHCs, and maternity centres."""
    field_mask = ",".join([
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.nationalPhoneNumber",
        "places.internationalPhoneNumber",
        "places.rating",
        "places.userRatingCount",
        "places.regularOpeningHours",
        "places.currentOpeningHours",
        "places.googleMapsUri",
        "places.types",
        "places.primaryType",
        "places.businessStatus",
    ])
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": field_mask,
    }
    radius_m = min(50000.0, max(500.0, float(radius_km) * 1000.0))

    raw_places_by_id: Dict[str, Dict[str, Any]] = {}

    # 1. Nearby hospital search
    nearby_url = "https://places.googleapis.com/v1/places:searchNearby"
    nearby_body = {
        "includedTypes": ["hospital"],
        "maxResultCount": 20,
        "rankPreference": "DISTANCE",
        "locationRestriction": {
            "circle": {
                "center": {"latitude": lat, "longitude": lon},
                "radius": radius_m,
            }
        },
    }
    resp = requests.post(nearby_url, headers=headers, json=nearby_body, timeout=REQUEST_TIMEOUT_SECONDS)
    if resp.status_code == 429:
        return {"status": "rate_limited", "hospitals": [], "error": "Google Places API rate limit reached."}
    if resp.status_code >= 400:
        return {"status": "error", "hospitals": [], "error": f"Google Places API error (HTTP {resp.status_code})."}

    for p in (resp.json().get("places") or []):
        pid = p.get("id") or ""
        if pid and p.get("businessStatus", "OPERATIONAL") != "CLOSED_PERMANENTLY":
            raw_places_by_id[pid] = p

    # 2. Targeted maternal/public facility text searches (PHC, CHC, maternity, OB-GYN)
    text_url = "https://places.googleapis.com/v1/places:searchText"
    for text_query in (
        "government hospital primary health centre community health centre",
        "maternity hospital obstetrics gynaecology hospital",
    ):
        text_body = {
            "textQuery": text_query,
            "maxResultCount": 15,
            "locationBias": {
                "circle": {
                    "center": {"latitude": lat, "longitude": lon},
                    "radius": radius_m,
                }
            },
        }
        try:
            t_resp = requests.post(text_url, headers=headers, json=text_body, timeout=REQUEST_TIMEOUT_SECONDS)
            if t_resp.status_code == 200:
                for p in (t_resp.json().get("places") or []):
                    pid = p.get("id") or ""
                    if pid and p.get("businessStatus", "OPERATIONAL") != "CLOSED_PERMANENTLY":
                        raw_places_by_id.setdefault(pid, p)
        except requests.RequestException:
            # Keep already retrieved nearby hospitals if supplemental text query times out
            pass

    hospitals: List[Dict[str, Any]] = []
    for p in raw_places_by_id.values():
        norm = _normalize_google_place(p, lat, lon)
        if norm and norm["distance_km"] <= float(radius_km):
            hospitals.append(norm)

    hospitals.sort(key=lambda h: h["distance_km"])
    return {
        "status": "ok" if hospitals else "empty",
        "hospitals": hospitals,
        "provider": "google_places",
        "attribution": "Powered by Google Maps Places API",
        "error": None if hospitals else f"No hospitals found within {radius_km:.0f} km via Google Places.",
    }


def _fetch_overpass_hospitals(lat: float, lon: float, radius_km: float) -> Dict[str, Any]:
    """Query live OpenStreetMap Overpass API for real hospitals, clinics, PHCs, CHCs, and maternity centres."""
    radius_m = int(min(50000, max(500, float(radius_km) * 1000)))
    query = (
        f"[out:json][timeout:6];"
        f"("
        f"nwr['amenity'='hospital'](around:{radius_m},{lat},{lon});"
        f"nwr['healthcare'='hospital'](around:{radius_m},{lat},{lon});"
        f"nwr['healthcare'='birthing_centre'](around:{radius_m},{lat},{lon});"
        f");"
        f"out center tags 80;"
    )

    last_error = "Could not reach OpenStreetMap Overpass API."
    for endpoint in _OVERPASS_ENDPOINTS:
        try:
            resp = requests.post(
                endpoint,
                data={"data": query},
                headers={"User-Agent": _HTTP_USER_AGENT, "Accept": "application/json"},
                timeout=6,
            )
            if resp.status_code == 429:
                return {
                    "status": "rate_limited",
                    "hospitals": [],
                    "provider": "openstreetmap_overpass",
                    "attribution": "Facility data © OpenStreetMap contributors",
                    "error": "OpenStreetMap search rate limit reached. Please wait a moment and try again.",
                }
            if resp.status_code >= 400:
                last_error = f"Overpass API error (HTTP {resp.status_code})."
                continue

            data = resp.json()
            seen_keys = set()
            hospitals: List[Dict[str, Any]] = []

            for el in (data.get("elements") or []):
                tags = el.get("tags") or {}
                name = str(tags.get("name") or tags.get("name:en") or "").strip()
                if not name:
                    continue

                center = el.get("center") or {}
                p_lat = el.get("lat") if el.get("lat") is not None else center.get("lat")
                p_lon = el.get("lon") if el.get("lon") is not None else center.get("lon")
                if not _is_valid_lat_lon(p_lat, p_lon):
                    continue
                p_lat, p_lon = float(p_lat), float(p_lon)

                dist_km = round(geodesic((lat, lon), (p_lat, p_lon)).km, 2)
                if dist_km > float(radius_km):
                    continue

                dedup_key = (re.sub(r"\s+", " ", name.lower()), round(p_lat, 4), round(p_lon, 4))
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                phone = str(
                    tags.get("phone")
                    or tags.get("contact:phone")
                    or tags.get("contact:mobile")
                    or ""
                ).strip() or "Not available"
                hours = str(tags.get("opening_hours") or "").strip() or "Not available"
                emerg_tag = str(tags.get("emergency") or "").strip().lower()
                emergency_verified: Optional[bool] = True if emerg_tag == "yes" else None

                hospitals.append({
                    "place_id": f"osm_{el.get('type', 'n')}_{el.get('id', '')}",
                    "name": name,
                    "category": _classify_facility_category(name, tags=tags),
                    "address": _format_osm_address(tags),
                    "lat": p_lat,
                    "lon": p_lon,
                    "distance_km": dist_km,
                    "phone": phone,
                    "rating": None,
                    "user_ratings_total": None,
                    "operating_hours": hours,
                    "emergency_verified": emergency_verified,
                    "google_maps_directions_url": _build_directions_url(lat, lon, p_lat, p_lon),
                    "google_maps_place_url": _build_place_url(p_lat, p_lon, name),
                    "source": "openstreetmap_overpass",
                    "attribution": "Facility data © OpenStreetMap contributors",
                })

            hospitals.sort(key=lambda h: h["distance_km"])
            return {
                "status": "ok" if hospitals else "empty",
                "hospitals": hospitals,
                "provider": "openstreetmap_overpass",
                "attribution": "Facility data © OpenStreetMap contributors",
                "error": None if hospitals else f"No verified facilities found in OpenStreetMap within {radius_km:.0f} km.",
            }
        except requests.Timeout:
            last_error = "Hospital lookup request timed out."
        except requests.RequestException as exc:
            last_error = f"Network error during hospital lookup: {exc}"
        except ValueError:
            last_error = "Invalid JSON received from hospital directory provider."

    return {
        "status": "error",
        "hospitals": [],
        "provider": "openstreetmap_overpass",
        "attribution": "Facility data © OpenStreetMap contributors",
        "error": last_error,
    }


def _fetch_nominatim_hospitals(lat: float, lon: float, radius_km: float) -> Dict[str, Any]:
    """
    Query live OpenStreetMap Nominatim API around (lat, lon) for hospitals, PHCs, CHCs,
    and maternity/OB-GYN centres when Overpass is overloaded or unavailable.
    """
    headers = {"User-Agent": _HTTP_USER_AGENT, "Accept": "application/json"}
    area_parts: List[str] = []
    try:
        rev_resp = requests.get(
            _NOMINATIM_REVERSE_URL,
            params={"lat": lat, "lon": lon, "format": "json", "addressdetails": 1},
            headers=headers,
            timeout=8,
        )
        if rev_resp.status_code == 200:
            rev_payload = rev_resp.json()
            addr = (rev_payload.get("address") or {}) if isinstance(rev_payload, dict) else {}
            for key in ("suburb", "town", "city", "county", "state_district", "state"):
                val = str(addr.get(key) or "").strip()
                if val and val not in area_parts:
                    area_parts.append(val)
    except requests.RequestException:
        pass

    # Spatial bounding viewbox biasing Nominatim toward user's radius
    lat_delta = max(0.05, float(radius_km) / 111.0)
    lon_delta = max(0.05, float(radius_km) / (111.0 * max(0.2, abs(math.cos(math.radians(lat))))))
    viewbox = f"{lon - lon_delta:.4f},{lat + lat_delta:.4f},{lon + lon_delta:.4f},{lat - lat_delta:.4f}"

    primary_area = area_parts[1] if len(area_parts) > 1 else (area_parts[0] if area_parts else "")
    queries = [
        f"hospital {primary_area}".strip(),
        f"maternity hospital {primary_area}".strip(),
        f"primary health centre {primary_area}".strip(),
        f"government hospital {primary_area}".strip(),
    ]

    seen_keys = set()
    hospitals: List[Dict[str, Any]] = []
    had_rate_limit = False
    last_err = ""

    for idx, q in enumerate(queries):
        if not q:
            continue
        if idx > 0:
            time.sleep(0.2)
        try:
            resp = requests.get(
                _NOMINATIM_SEARCH_URL,
                params={
                    "q": q,
                    "format": "json",
                    "limit": 25,
                    "viewbox": viewbox,
                    "bounded": 0,
                    "extratags": 1,
                    "addressdetails": 1,
                },
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if resp.status_code == 429:
                had_rate_limit = True
                break
            if resp.status_code >= 400:
                last_err = f"Nominatim lookup error (HTTP {resp.status_code})."
                continue

            raw_items = resp.json()
            for item in (raw_items if isinstance(raw_items, list) else []):
                if item.get("class") not in {"amenity", "healthcare"}:
                    continue
                if item.get("type") not in {"hospital", "clinic", "birthing_centre", "doctors", "healthcare", "centre"}:
                    continue

                p_lat, p_lon = item.get("lat"), item.get("lon")
                if not _is_valid_lat_lon(p_lat, p_lon):
                    continue
                p_lat, p_lon = float(p_lat), float(p_lon)

                dist_km = round(geodesic((lat, lon), (p_lat, p_lon)).km, 2)
                if dist_km > float(radius_km):
                    continue

                raw_name = str(item.get("name") or "").strip()
                if not raw_name:
                    disp_first = str(item.get("display_name") or "").split(",")[0].strip()
                    if any(k in disp_first.lower() for k in ("hospital", "clinic", "maternity", "health", "phc", "chc", "medical", "nursing")):
                        raw_name = disp_first
                if not raw_name:
                    continue

                dedup_k = (re.sub(r"\s+", " ", raw_name.lower()), round(p_lat, 4), round(p_lon, 4))
                if dedup_k in seen_keys:
                    continue
                seen_keys.add(dedup_k)

                extratags = item.get("extratags") or {}
                addr_dict = item.get("address") or {}
                merged_tags = dict(extratags)
                merged_tags.setdefault("amenity", item.get("type"))
                if not merged_tags.get("addr:full") and item.get("display_name"):
                    addr_parts = [p.strip() for p in str(item["display_name"]).split(",")[1:5] if p.strip()]
                    merged_tags["addr:full"] = ", ".join(addr_parts) if addr_parts else _format_osm_address(addr_dict)

                phone = str(
                    extratags.get("phone")
                    or extratags.get("contact:phone")
                    or extratags.get("contact:mobile")
                    or ""
                ).strip() or "Not available"
                hours = str(extratags.get("opening_hours") or "").strip() or "Not available"
                emerg_tag = str(extratags.get("emergency") or "").strip().lower()
                emergency_verified: Optional[bool] = True if emerg_tag == "yes" else None

                hospitals.append({
                    "place_id": f"osm_{item.get('osm_type', 'n')}_{item.get('osm_id', '')}",
                    "name": raw_name,
                    "category": _classify_facility_category(raw_name, tags=merged_tags),
                    "address": merged_tags.get("addr:full") or "Not available",
                    "lat": p_lat,
                    "lon": p_lon,
                    "distance_km": dist_km,
                    "phone": phone,
                    "rating": None,
                    "user_ratings_total": None,
                    "operating_hours": hours,
                    "emergency_verified": emergency_verified,
                    "google_maps_directions_url": _build_directions_url(lat, lon, p_lat, p_lon),
                    "google_maps_place_url": _build_place_url(p_lat, p_lon, raw_name),
                    "source": "openstreetmap_nominatim",
                    "attribution": "Facility data © OpenStreetMap contributors",
                })
        except requests.Timeout:
            last_err = "Location hospital lookup timed out."
        except (requests.RequestException, ValueError) as exc:
            last_err = f"Network error during hospital lookup: {exc}"

    hospitals.sort(key=lambda h: h["distance_km"])
    if had_rate_limit and not hospitals:
        return {
            "status": "rate_limited",
            "hospitals": [],
            "provider": "openstreetmap_nominatim",
            "attribution": "Facility data © OpenStreetMap contributors",
            "error": "OpenStreetMap rate limit reached. Please try again in a few seconds.",
        }
    if not hospitals and last_err:
        return {
            "status": "error",
            "hospitals": [],
            "provider": "openstreetmap_nominatim",
            "attribution": "Facility data © OpenStreetMap contributors",
            "error": last_err,
        }
    return {
        "status": "ok" if hospitals else "empty",
        "hospitals": hospitals,
        "provider": "openstreetmap_nominatim",
        "attribution": "Facility data © OpenStreetMap contributors",
        "error": None if hospitals else f"No verified facilities found within {radius_km:.0f} km.",
    }


def discover_nearby_hospitals(
    lat: float,
    lon: float,
    radius_km: float = DEFAULT_SEARCH_RADIUS_KM,
    facility_filter: str = "All",
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Discover real hospitals around (lat, lon) within radius_km.
    Uses Google Places API when configured, or OpenStreetMap Overpass API otherwise.
    Caches results briefly and enforces rate-limit cooldowns.
    """
    if not _is_valid_lat_lon(lat, lon):
        return {
            "status": "error",
            "hospitals": [],
            "provider": "none",
            "attribution": "",
            "error": "Valid latitude and longitude are required to discover nearby hospitals.",
        }

    lat, lon = float(lat), float(lon)
    radius_km = min(MAX_SEARCH_RADIUS_KM, max(MIN_SEARCH_RADIUS_KM, float(radius_km)))
    api_key = get_google_maps_api_key()
    provider_key = "google_places" if api_key else "openstreetmap_overpass"
    cache_key = (round(lat, 3), round(lon, 3), round(radius_km, 1), provider_key)
    now = time.time()

    with _cache_lock:
        cooldown_until = _rate_limit_until.get(provider_key, 0.0)
        if now < cooldown_until and not force_refresh:
            cached_base = _discovery_cache.get(cache_key)
            if cached_base:
                base_res = cached_base[1]
            else:
                return {
                    "status": "rate_limited",
                    "hospitals": [],
                    "provider": provider_key,
                    "attribution": "",
                    "error": "Hospital search temporarily rate-limited. Please wait a few seconds before retrying.",
                }
        elif not force_refresh and cache_key in _discovery_cache:
            ts, cached_res = _discovery_cache[cache_key]
            if (now - ts) < CACHE_TTL_SECONDS:
                base_res = cached_res
            else:
                base_res = None
        else:
            base_res = None

    if base_res is None:
        if api_key:
            try:
                base_res = _fetch_google_places(lat, lon, radius_km, api_key)
            except requests.RequestException as exc:
                base_res = {
                    "status": "error",
                    "hospitals": [],
                    "provider": "google_places",
                    "attribution": "Powered by Google Maps Places API",
                    "error": f"Google Places API network error: {exc}",
                }
            # Fallback to OSM Overpass / Nominatim if Google Places errored/rate-limited due to key/quota
            if base_res.get("status") in {"error", "rate_limited"}:
                if now >= _rate_limit_until.get("overpass_fail", 0.0):
                    fallback = _fetch_overpass_hospitals(lat, lon, radius_km)
                    if fallback.get("status") == "error":
                        with _cache_lock:
                            _rate_limit_until["overpass_fail"] = time.time() + 180
                else:
                    fallback = {"status": "error"}
                if fallback.get("status") != "ok":
                    fallback = _fetch_nominatim_hospitals(lat, lon, radius_km)
                if fallback.get("status") == "ok":
                    base_res = fallback
        else:
            if now >= _rate_limit_until.get("overpass_fail", 0.0):
                base_res = _fetch_overpass_hospitals(lat, lon, radius_km)
                if base_res.get("status") == "error":
                    with _cache_lock:
                        _rate_limit_until["overpass_fail"] = time.time() + 180
            else:
                base_res = {"status": "error"}
            if base_res.get("status") != "ok":
                nom_res = _fetch_nominatim_hospitals(lat, lon, radius_km)
                if nom_res.get("status") in {"ok", "empty"} or base_res.get("status") == "error":
                    base_res = nom_res

        with _cache_lock:
            if base_res.get("status") == "rate_limited":
                _rate_limit_until[provider_key] = time.time() + RATE_LIMIT_COOLDOWN_SECONDS
            elif base_res.get("status") in {"ok", "empty"}:
                _discovery_cache[cache_key] = (time.time(), base_res)

    filtered = [h for h in (base_res.get("hospitals") or []) if _matches_filter(h, facility_filter)]
    # Recompute exact distance relative to exact user coords rather than cache-bucket rounding
    recomputed: List[Dict[str, Any]] = []
    for h in filtered:
        h_copy = dict(h)
        h_copy["distance_km"] = round(geodesic((lat, lon), (h_copy["lat"], h_copy["lon"])).km, 2)
        h_copy["google_maps_directions_url"] = _build_directions_url(lat, lon, h_copy["lat"], h_copy["lon"])
        recomputed.append(h_copy)
    recomputed.sort(key=lambda x: x["distance_km"])

    status = base_res.get("status", "empty")
    error = base_res.get("error")
    if status == "ok" and not recomputed:
        status = "empty"
        error = f"No '{facility_filter}' facilities matched within {radius_km:.0f} km."

    return {
        "status": status,
        "hospitals": recomputed,
        "provider": base_res.get("provider", provider_key),
        "attribution": base_res.get("attribution", ""),
        "error": error,
    }


def geocode_manual_location(query: str) -> Dict[str, Any]:
    """
    Resolve a user-entered address, town, village, or pincode to real coordinates.
    Never returns hardcoded default sample coordinates.
    """
    q = re.sub(r"\s+", " ", (query or "").strip())
    if len(q) < 2:
        return {"status": "error", "error": "Please enter a valid city, village, address, or pincode."}

    cache_k = q.lower()
    now = time.time()
    with _cache_lock:
        if cache_k in _geocode_cache:
            ts, cached = _geocode_cache[cache_k]
            if (now - ts) < CACHE_TTL_SECONDS:
                return cached

    api_key = get_google_maps_api_key()
    if api_key:
        try:
            resp = requests.get(
                "https://maps.googleapis.com/maps/api/geocode/json",
                params={"address": q, "key": api_key},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            if resp.status_code == 200:
                payload = resp.json()
                results = payload.get("results") or []
                if results:
                    loc = results[0]["geometry"]["location"]
                    res = {
                        "status": "ok",
                        "lat": float(loc["lat"]),
                        "lon": float(loc["lng"]),
                        "display_name": results[0].get("formatted_address", q),
                        "provider": "google_geocoding",
                    }
                    with _cache_lock:
                        _geocode_cache[cache_k] = (time.time(), res)
                    return res
        except (requests.RequestException, KeyError, TypeError, ValueError):
            pass

    # Fallback to Nominatim real-world geocoding
    try:
        resp = requests.get(
            _NOMINATIM_SEARCH_URL,
            params={"q": q, "format": "json", "limit": 1, "addressdetails": 1},
            headers={"User-Agent": _HTTP_USER_AGENT},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        if resp.status_code == 429:
            return {"status": "rate_limited", "error": "Location lookup rate limit reached. Please retry or enter coordinates directly."}
        if resp.status_code >= 400:
            return {"status": "error", "error": f"Location lookup failed (HTTP {resp.status_code})."}
        items = resp.json()
        if not items:
            return {"status": "empty", "error": f"Could not find coordinates for '{q}'. Try a nearby town/city or enter latitude & longitude."}
        first = items[0]
        res = {
            "status": "ok",
            "lat": float(first["lat"]),
            "lon": float(first["lon"]),
            "display_name": str(first.get("display_name") or q),
            "provider": "nominatim_osm",
        }
        with _cache_lock:
            _geocode_cache[cache_k] = (time.time(), res)
        return res
    except requests.Timeout:
        return {"status": "error", "error": "Location lookup timed out."}
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        return {"status": "error", "error": f"Unable to resolve location: {exc}"}
