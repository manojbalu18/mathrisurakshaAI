import os
import unittest
from unittest.mock import patch
import requests
from streamlit.testing.v1 import AppTest

import hospital_discovery_service as hds


REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

_OLD_FAKE_MARKERS = (
    "Kondapur Community Health Centre & Maternity Wing",
    "Moinabad 24/7 Primary Health Centre (PHC)",
    "Chilkur Rural Maternity Sub-Centre",
    "Himayath Sagar Maternal & Child Welfare Centre",
    "Chevella Area Sub-District Hospital",
    "District Women & Child Motherhood Hospital",
    "Dr. Ananya Rao",
    "50 Beds (30 Maternal Beds)",
    "Rampur (Lat:",
)


class TestHospitalDiscoveryService(unittest.TestCase):
    def setUp(self):
        hds.clear_discovery_cache()

    def tearDown(self):
        hds.clear_discovery_cache()

    def test_1_google_places_discovery_parses_real_fields_and_missing_as_not_available(self):
        nearby_json = {
            "places": [
                {
                    "id": "ChIJTest123",
                    "displayName": {"text": "Niloufer Government Maternity Hospital"},
                    "formattedAddress": "Red Hills, Lakdikapul, Hyderabad, Telangana 500004",
                    "location": {"latitude": 17.4005, "longitude": 78.4636},
                    "nationalPhoneNumber": "040 2331 4095",
                    "rating": 4.1,
                    "userRatingCount": 842,
                    "currentOpeningHours": {"openNow": True, "weekdayDescriptions": ["Monday: Open 24 hours"]},
                    "googleMapsUri": "https://maps.google.com/?cid=12345",
                    "types": ["hospital"],
                },
                {
                    "id": "ChIJMissingFields",
                    "displayName": {"text": "Sub-District CHC Unit"},
                    "location": {"latitude": 17.4120, "longitude": 78.4710},
                    "types": ["hospital"],
                },
            ]
        }

        class _FakeResp:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self._payload = payload

            def json(self):
                return self._payload

        def fake_post(url, headers=None, json=None, data=None, timeout=None):
            if "searchNearby" in url:
                return _FakeResp(200, nearby_json)
            return _FakeResp(200, {"places": []})

        with patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": "fake-google-key"}):
            with patch("hospital_discovery_service.requests.post", side_effect=fake_post):
                res = hds.discover_nearby_hospitals(17.3950, 78.4650, radius_km=10.0)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["provider"], "google_places")
        self.assertIn("Google", res["attribution"])
        self.assertEqual(len(res["hospitals"]), 2)

        first = res["hospitals"][0]
        self.assertEqual(first["name"], "Niloufer Government Maternity Hospital")
        self.assertEqual(first["phone"], "040 2331 4095")
        self.assertEqual(first["rating"], 4.1)
        self.assertIn("Open now", first["operating_hours"])
        self.assertIsNone(first["emergency_verified"])
        self.assertIn("google.com/maps/dir/", first["google_maps_directions_url"])
        self.assertEqual(first["google_maps_place_url"], "https://maps.google.com/?cid=12345")

        second = res["hospitals"][1]
        self.assertEqual(second["address"], "Not available")
        self.assertEqual(second["phone"], "Not available")
        self.assertEqual(second["operating_hours"], "Not available")
        self.assertIsNone(second["rating"])

    def test_2_radius_filtering_and_cache_recomputes_distance(self):
        far_json = {
            "places": [
                {
                    "id": "FarHosp",
                    "displayName": {"text": "Far Away Hospital"},
                    "location": {"latitude": 18.2000, "longitude": 79.2000},
                },
                {
                    "id": "NearPHC",
                    "displayName": {"text": "Local Primary Health Centre"},
                    "location": {"latitude": 17.4000, "longitude": 78.4700},
                },
            ]
        }

        class _FakeResp:
            status_code = 200
            def json(self):
                return far_json

        with patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": "fake-google-key"}):
            with patch("hospital_discovery_service.requests.post", return_value=_FakeResp()) as mock_post:
                r1 = hds.discover_nearby_hospitals(17.3950, 78.4650, radius_km=10.0)
                # Slightly moved within same cache bucket -> cache hit, distance recomputed cleanly
                r2 = hds.discover_nearby_hospitals(17.3954, 78.4654, radius_km=10.0)

        self.assertEqual(len(r1["hospitals"]), 1)
        self.assertEqual(r1["hospitals"][0]["name"], "Local Primary Health Centre")
        self.assertEqual(r1["hospitals"][0]["category"], "Primary Health Centre (PHC)")
        self.assertEqual(len(r2["hospitals"]), 1)
        self.assertNotEqual(r1["hospitals"][0]["distance_km"], r2["hospitals"][0]["distance_km"])
        # SearchNearby (1) + 2 searchText queries on first call only; second call served from cache
        self.assertEqual(mock_post.call_count, 3)

    def test_3_empty_results_rate_limit_and_timeout_never_return_fake_hospitals(self):
        class _Resp:
            def __init__(self, code, data):
                self.status_code = code
                self._data = data
            def json(self):
                return self._data

        # Empty Overpass + Empty Nominatim -> empty list, no fake hospitals
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GOOGLE_MAPS_API_KEY", None)
            os.environ.pop("GOOGLE_PLACES_API_KEY", None)
            os.environ.pop("GMAPS_API_KEY", None)
            with patch("hospital_discovery_service.requests.post", return_value=_Resp(200, {"elements": []})):
                with patch("hospital_discovery_service.requests.get", return_value=_Resp(200, [])):
                    empty_res = hds.discover_nearby_hospitals(12.3456, 76.5432, radius_km=10.0)
                    self.assertEqual(empty_res["status"], "empty")
                    self.assertEqual(empty_res["hospitals"], [])

            hds.clear_discovery_cache()
            # Rate limit 429 on Overpass + Nominatim -> rate_limited status, empty list
            with patch("hospital_discovery_service.requests.post", return_value=_Resp(429, {})):
                with patch("hospital_discovery_service.requests.get", return_value=_Resp(429, {})):
                    rl_res = hds.discover_nearby_hospitals(12.3456, 76.5432, radius_km=10.0)
                    self.assertEqual(rl_res["status"], "rate_limited")
                    self.assertEqual(rl_res["hospitals"], [])

            hds.clear_discovery_cache()
            # Network timeout -> error status, empty list
            with patch("hospital_discovery_service.requests.post", side_effect=requests.Timeout("timed out")):
                with patch("hospital_discovery_service.requests.get", side_effect=requests.Timeout("timed out")):
                    err_res = hds.discover_nearby_hospitals(12.3456, 76.5432, radius_km=10.0)
                    self.assertEqual(err_res["status"], "error")
                    self.assertEqual(err_res["hospitals"], [])

    def test_4_live_real_world_nominatim_geocode_and_discovery(self):
        geo = hds.geocode_manual_location("Secunderabad, Telangana")
        self.assertEqual(geo["status"], "ok")
        self.assertGreater(geo["lat"], 17.0)
        self.assertGreater(geo["lon"], 78.0)

        res = hds.discover_nearby_hospitals(geo["lat"], geo["lon"], radius_km=10.0)
        self.assertEqual(res["status"], "ok")
        self.assertGreater(len(res["hospitals"]), 0)
        for h in res["hospitals"]:
            self.assertLessEqual(h["distance_km"], 10.0)
            for fake in _OLD_FAKE_MARKERS:
                self.assertNotIn(fake, h["name"])


class TestLiveLocationMapUI(unittest.TestCase):
    def setUp(self):
        hds.clear_discovery_cache()

    def test_5_ui_permission_pending_or_denied_never_uses_hardcoded_coords_or_sample_hospitals(self):
        os.chdir(REPO_ROOT)
        at = AppTest.from_file(os.path.join(REPO_ROOT, "app.py"), default_timeout=30)
        at.session_state["logged_in"] = True
        at.session_state["role"] = "Mother"
        at.session_state["unique_id"] = "__TEST_MAP_USER__"
        at.session_state["mother_name"] = "Test Mother"
        at.session_state["language"] = "English"
        at.session_state["mother_page"] = "Live Location & Map"
        at.run()
        self.assertFalse(at.exception, f"Map page exception: {at.exception}")

        html_blob = " ".join(getattr(h, "body", "") or getattr(h, "value", "") for h in at.get("html"))
        md_blob = " ".join(m.value for m in at.markdown)
        combined = html_blob + " " + md_blob
        self.assertIn("Location Required", combined)
        for fake in _OLD_FAKE_MARKERS:
            self.assertNotIn(fake, combined)
        self.assertNotIn("17.3850", combined)

    def test_6_ui_manual_location_and_empty_vs_verified_results(self):
        os.chdir(REPO_ROOT)
        sample_hospitals = {
            "status": "ok",
            "provider": "google_places",
            "attribution": "Powered by Google Maps Places API",
            "error": None,
            "hospitals": [
                {
                    "place_id": "p1",
                    "name": "Gandhi Government General Hospital",
                    "category": "Government Hospital",
                    "address": "Musheerabad, Secunderabad, Telangana",
                    "lat": 17.4239,
                    "lon": 78.5020,
                    "distance_km": 1.15,
                    "phone": "040 2750 5566",
                    "rating": 4.0,
                    "user_ratings_total": 1200,
                    "operating_hours": "Open 24 hours",
                    "emergency_verified": None,
                    "google_maps_directions_url": "https://www.google.com/maps/dir/?api=1&origin=17.4337,78.5007&destination=17.4239,78.5020",
                    "google_maps_place_url": "https://www.google.com/maps/search/?api=1&query=17.4239,78.5020",
                    "source": "google_places",
                    "attribution": "Powered by Google Maps Places API",
                }
            ],
        }

        with patch("hospital_discovery_service.discover_nearby_hospitals", return_value=sample_hospitals):
            with patch("hospital_discovery_service.geocode_manual_location", return_value={
                "status": "ok", "lat": 17.4337, "lon": 78.5007, "display_name": "Secunderabad, Telangana", "provider": "nominatim_osm"
            }):
                at = AppTest.from_file(os.path.join(REPO_ROOT, "app.py"), default_timeout=30)
                at.session_state["logged_in"] = True
                at.session_state["role"] = "Mother"
                at.session_state["unique_id"] = "__TEST_MAP_USER__"
                at.session_state["mother_name"] = "Test Mother"
                at.session_state["language"] = "English"
                at.session_state["mother_page"] = "Live Location & Map"
                at.run()

                [ti for ti in at.text_input if ti.key == "manual_loc_query"][0].set_value("Secunderabad")
                [b for b in at.button if b.key == "btn_apply_manual_addr"][0].click()
                at.run()

        self.assertFalse(at.exception, f"Manual location UI error: {at.exception}")
        html_blob = " ".join(getattr(h, "body", "") or getattr(h, "value", "") for h in at.get("html"))
        self.assertIn("Manually entered location", html_blob)
        self.assertIn("Gandhi Government General Hospital", html_blob)
        self.assertIn("1.15 km", html_blob)
        self.assertIn("Not available (unverified", html_blob)
        for fake in _OLD_FAKE_MARKERS:
            self.assertNotIn(fake, html_blob)

    def test_7_ui_gps_derived_location_and_api_failure_display(self):
        os.chdir(REPO_ROOT)
        with patch("hospital_discovery_service.discover_nearby_hospitals", return_value={
            "status": "error", "hospitals": [], "provider": "openstreetmap_overpass", "attribution": "", "error": "Hospital lookup request timed out."
        }):
            at = AppTest.from_file(os.path.join(REPO_ROOT, "app.py"), default_timeout=30)
            at.session_state["logged_in"] = True
            at.session_state["role"] = "Mother"
            at.session_state["unique_id"] = "__TEST_MAP_USER__"
            at.session_state["mother_name"] = "Test Mother"
            at.session_state["language"] = "English"
            at.session_state["mother_page"] = "Live Location & Map"
            at.session_state["location_mode"] = "gps"
            at.session_state["gps_coords"] = (17.4401, 78.4981)
            at.run()

        self.assertFalse(at.exception)
        html_blob = " ".join(getattr(h, "body", "") or getattr(h, "value", "") for h in at.get("html"))
        self.assertIn("GPS-derived (Browser Geolocation)", html_blob)
        self.assertTrue(any("timed out" in e.value.lower() for e in at.error))
        for fake in _OLD_FAKE_MARKERS:
            self.assertNotIn(fake, html_blob)


if __name__ == "__main__":
    unittest.main()
