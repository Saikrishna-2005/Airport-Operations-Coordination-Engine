import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import airport_board, auth, flights, research
from app.core.dependencies import get_current_user
from app.research_agent.tools import cirium_tool
from app.research_agent.schemas import (
    DataMode,
    ResearchResult,
    ResultStatus,
)
from app.research_agent.tools.flight_tool import FlightToolOutput


class CiriumAccessControlTests(unittest.TestCase):
    def setUp(self):
        self.user = {"user_id": "test-user", "username": "test", "role": "operator"}
        app = FastAPI()
        app.include_router(auth.router)
        app.include_router(airport_board.router)
        app.include_router(flights.router)
        app.include_router(research.router)
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.app = app
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_unauthenticated_board_read_is_rejected(self):
        self.app.dependency_overrides.pop(get_current_user)

        response = self.client.get("/api/airport-board/DEL")

        self.assertEqual(response.status_code, 401)

    def test_live_board_gets_are_snapshot_only_even_when_flag_is_false_or_missing(self):
        with patch.object(airport_board.settings, "DATA_MODE", "live"), \
             patch.object(
                 airport_board,
                 "resolve",
                 return_value=type("AirportStub", (), {"code": "DEL"})(),
             ), \
             patch.object(
                 airport_board,
                 "_snapshot_only_board",
                 return_value={"snapshot_status": "UNAVAILABLE", "rows": []},
             ) as snapshot_read, \
             patch.object(airport_board, "_coalesced_live_board") as live_refresh, \
             patch.object(airport_board, "get_airport_board") as provider:
            omitted = self.client.get("/api/airport-board/DEL")
            explicitly_false = self.client.get(
                "/api/airport-board/DEL",
                params={"snapshot_only": "false"},
            )

        self.assertEqual(omitted.status_code, 200)
        self.assertEqual(explicitly_false.status_code, 200)
        self.assertEqual(snapshot_read.call_count, 2)
        live_refresh.assert_not_called()
        provider.assert_not_called()

    def test_non_admin_live_refresh_uses_authenticated_identity_and_cannot_force_cache_bypass(self):
        result = {
            "data_mode": "live",
            "rows": [],
            "refresh_attempted": False,
            "refresh_outcome": "cached_fresh",
        }
        with patch.object(airport_board.settings, "DATA_MODE", "live"), \
             patch.object(airport_board, "resolve") as resolve_airport, \
             patch.object(
                 airport_board,
                 "_coalesced_live_board",
                 return_value=result,
             ) as live_refresh, \
             patch.object(airport_board, "get_airport_board") as provider:
            response = self.client.post(
                "/api/airport-board/DEL/refresh",
                params={"force": "true"},
            )

        self.assertEqual(response.status_code, 200)
        resolve_airport.assert_called_once_with("DEL")
        live_refresh.assert_called_once()
        self.assertEqual(live_refresh.call_args.kwargs["initiator_user_id"], "test-user")
        self.assertFalse(live_refresh.call_args.kwargs["force_refresh"])
        self.assertFalse(live_refresh.call_args.kwargs["rate_limit_exempt"])
        provider.assert_not_called()

    def test_admin_live_refresh_remains_available(self):
        self.user = {"user_id": "admin-user", "username": "admin", "role": "admin"}
        result = {"data_mode": "live", "rows": [], "refresh_attempted": True}
        with patch.object(airport_board.settings, "DATA_MODE", "live"), \
             patch.object(
                 airport_board,
                 "resolve",
                 return_value=type("AirportStub", (), {"code": "DEL"})(),
             ), \
             patch.object(
                 airport_board,
                 "_coalesced_live_board",
                 return_value=result,
             ) as live_refresh:
            response = self.client.post(
                "/api/airport-board/DEL/refresh",
                params={"force": "false"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), result)
        live_refresh.assert_called_once()
        self.assertFalse(live_refresh.call_args.kwargs["force_refresh"])
        self.assertEqual(live_refresh.call_args.kwargs["initiator_user_id"], "admin-user")
        self.assertTrue(live_refresh.call_args.kwargs["rate_limit_exempt"])

    def test_internal_live_board_call_requires_refresh_initiation_callback(self):
        with patch.object(cirium_tool.settings, "DATA_MODE", "live"), \
             patch.object(cirium_tool, "_get_live_flights") as live_flights:
            response = cirium_tool.get_airport_board("DEL")

        self.assertEqual(response["errors"][0]["code"], "CIRIUM_REFRESH_INITIATOR_REQUIRED")
        live_flights.assert_not_called()

    def test_synthetic_refresh_remains_available_to_authenticated_users(self):
        result = {
            "rows": [],
            "sources": [],
            "errors": [],
            "data_mode": "synthetic",
        }
        with patch.object(airport_board.settings, "DATA_MODE", "synthetic"), \
             patch.object(
                 airport_board,
                 "get_airport_board",
                 return_value=result,
             ):
            response = self.client.post("/api/airport-board/DEL/refresh")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["snapshot_status"], "SYNTHETIC")

    def test_non_admin_live_research_cannot_reach_flight_provider(self):
        request = {
            "airport_code": "DEL",
            "disruption_description": "Flight delay",
            "affected_flights": ["AI101"],
            "research_requirements": ["flight status"],
        }
        with patch.object(research.research_settings, "DATA_MODE", "live"), \
             patch.object(research.research_settings, "FLIGHT_INTEGRATION_ENABLED", True), \
             patch.object(research.research_settings, "FLIGHT_OPERATIONAL_PROVIDER", "cirium"), \
             patch.object(research, "run_research_agent") as run_research:
            response = self.client.post("/api/research/execute", json=request)

        self.assertEqual(response.status_code, 403)
        run_research.assert_not_called()

    def test_admin_live_research_remains_available_with_mocked_agent(self):
        self.user = {"user_id": "admin-user", "username": "admin", "role": "admin"}
        result = ResearchResult(
            request_id="request-1",
            workflow_id="workflow-1",
            status=ResultStatus.success,
            airport_code="DEL",
            data_mode=DataMode.live,
            summary="Mocked live research result.",
        )
        request = {
            "airport_code": "DEL",
            "disruption_description": "Flight delay",
            "affected_flights": ["AI101"],
            "research_requirements": ["flight status"],
        }
        with patch.object(research.research_settings, "DATA_MODE", "live"), \
             patch.object(research.research_settings, "FLIGHT_INTEGRATION_ENABLED", True), \
             patch.object(research.research_settings, "FLIGHT_OPERATIONAL_PROVIDER", "cirium"), \
             patch.object(research, "run_research_agent", return_value=result) as run_research:
            response = self.client.post("/api/research/execute", json=request)

        self.assertEqual(response.status_code, 200)
        run_research.assert_called_once()

    def test_live_research_without_flight_lookup_remains_available(self):
        result = ResearchResult(
            request_id="request-1",
            workflow_id="workflow-1",
            status=ResultStatus.success,
            airport_code="DEL",
            data_mode=DataMode.live,
            summary="Mocked weather-only research result.",
        )
        request = {
            "airport_code": "DEL",
            "disruption_description": "Weather disruption",
            "affected_flights": [],
            "research_requirements": ["weather"],
        }
        with patch.object(research.research_settings, "DATA_MODE", "live"), \
             patch.object(research.research_settings, "FLIGHT_INTEGRATION_ENABLED", True), \
             patch.object(research.research_settings, "FLIGHT_OPERATIONAL_PROVIDER", "cirium"), \
             patch.object(research, "run_research_agent", return_value=result) as run_research:
            response = self.client.post("/api/research/execute", json=request)

        self.assertEqual(response.status_code, 200)
        run_research.assert_called_once()

    def test_non_admin_live_flight_intelligence_is_rejected(self):
        request = {"airport_code": "DEL", "flight_identifiers": ["AI101"]}
        with patch.object(flights.research_settings, "DATA_MODE", "live"), \
             patch.object(flights.research_settings, "FLIGHT_INTEGRATION_ENABLED", True), \
             patch.object(flights.research_settings, "FLIGHT_OPERATIONAL_PROVIDER", "cirium"), \
             patch.object(flights, "get_integrated_flights") as get_flights:
            response = self.client.post("/api/flights/intelligence", json=request)

        self.assertEqual(response.status_code, 403)
        get_flights.assert_not_called()

    def test_admin_live_flight_intelligence_remains_available(self):
        self.user = {"user_id": "admin-user", "username": "admin", "role": "admin"}
        request = {"airport_code": "DEL", "flight_identifiers": ["AI101"]}
        with patch.object(flights.research_settings, "DATA_MODE", "live"), \
             patch.object(flights.research_settings, "FLIGHT_INTEGRATION_ENABLED", True), \
             patch.object(flights.research_settings, "FLIGHT_OPERATIONAL_PROVIDER", "cirium"), \
             patch.object(
                 flights,
                 "get_integrated_flights",
                 return_value=FlightToolOutput(),
             ) as get_flights:
            response = self.client.post("/api/flights/intelligence", json=request)

        self.assertEqual(response.status_code, 200)
        get_flights.assert_called_once()

    def test_public_signup_ignores_attempted_role_assignment(self):
        with patch.object(auth, "get_user_by_username", return_value=None), \
             patch.object(auth, "create_user") as create_user:
            response = self.client.post(
                "/auth/signup",
                json={
                    "username": "new-operator",
                    "password": "valid-password",
                    "confirm_password": "valid-password",
                    "role": "admin",
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["role"], "operator")
        self.assertEqual(create_user.call_args.kwargs["role"], "operator")


if __name__ == "__main__":
    unittest.main()
