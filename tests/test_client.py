"""Tests for WahooClient."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from wahoo_systm_mcp.client import (
    CHANNEL_ID_TO_NAME,
    DEFAULT_API_URL,
    DEFAULT_APP_PLATFORM,
    DEFAULT_APP_VERSION,
    DEFAULT_LOCALE,
    DEFAULT_TIMEOUT,
    FULL_FRONTAL_ID,
    HALF_MONTY_ID,
    AuthenticationError,
    InvalidCredentialsError,
    WahooAPIError,
    WahooClient,
)
from wahoo_systm_mcp.client.api import _calculate_heart_rate_zones, _noon_on
from wahoo_systm_mcp.client.config import ClientConfig

# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def client() -> AsyncIterator[WahooClient]:
    """Create a WahooClient instance."""
    client = WahooClient()
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture
async def authenticated_client() -> AsyncIterator[WahooClient]:
    """Create an authenticated WahooClient instance."""
    client = WahooClient()
    client._token = "test-token"
    try:
        yield client
    finally:
        await client.close()


def mock_response(data: Mapping[str, object], status_code: int = 200) -> httpx.Response:
    """Create a mock httpx.Response."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = status_code
    response.json.return_value = {"data": dict(data)}
    response.text = ""
    return response


def mock_error_response(errors: list[Mapping[str, object]]) -> httpx.Response:
    """Create a mock httpx.Response with GraphQL errors."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = 200
    response.json.return_value = {"errors": [dict(error) for error in errors]}
    response.text = ""
    return response


def mock_http_error_response(status_code: int, text: str) -> httpx.Response:
    """Create a mock httpx.Response with HTTP error."""
    response = MagicMock(spec=httpx.Response)
    response.status_code = status_code
    response.text = text
    return response


# =============================================================================
# Helper Function Tests
# =============================================================================


class TestCalculateHeartRateZones:
    """Tests for _calculate_heart_rate_zones helper."""

    def test_standard_lthr(self) -> None:
        """Test zone calculation with typical LTHR."""
        zones = _calculate_heart_rate_zones(165)
        assert len(zones) == 5
        assert zones[0].zone == 1
        assert zones[0].name == "Recovery"
        assert zones[0].min == 0
        assert zones[0].max == 114  # int(165 * 0.70) - 1 = 115 - 1 = 114
        assert zones[4].zone == 5
        assert zones[4].name == "Max"
        assert zones[4].max is None

    def test_zone_boundaries(self) -> None:
        """Test that zones have correct boundary percentages."""
        lthr = 170
        zones = _calculate_heart_rate_zones(lthr)
        # Zone 2: 70-87%
        assert zones[1].min == int(lthr * 0.70) + 1
        assert zones[1].max == int(lthr * 0.87) + 1
        # Zone 4: 96-100%
        assert zones[3].min == int(lthr * 0.96)
        assert zones[3].max == int(lthr * 1.00)


# =============================================================================
# Authentication Tests
# =============================================================================


class TestAuthentication:
    """Tests for authentication functionality."""

    async def test_authenticate_success(self, client: WahooClient) -> None:
        """Test successful authentication."""
        login_response = {
            "loginUser": {
                "status": "Success",
                "message": "Logged in",
                "token": "test-token-abc123",
                "user": {
                    "id": "user123",
                },
            }
        }

        with patch.object(client._client, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = mock_response(login_response)

            await client.authenticate("test@example.com", "password123")

            assert client._token == "test-token-abc123"
            assert client._rider_profile is None

            # Verify request
            mock_post.assert_called_once()
            call_args = mock_post.call_args
            assert call_args.args[0] == DEFAULT_API_URL
            body = call_args.kwargs["json"]
            assert body["variables"]["username"] == "test@example.com"
            assert body["variables"]["password"] == "password123"
            assert body["variables"]["appInformation"]["platform"] == "web"

    async def test_authenticate_failure(self, client: WahooClient) -> None:
        """Test authentication failure."""
        login_response = {
            "loginUser": {
                "status": "Error",
                "message": "Invalid credentials",
                "token": "",
                "user": {},
            }
        }

        with patch.object(client._client, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = mock_response(login_response)

            with pytest.raises(InvalidCredentialsError) as exc_info:
                await client.authenticate("test@example.com", "wrong-password")

            assert "Invalid credentials" in str(exc_info.value)
            assert client._token is None

    async def test_authenticate_bad_password(self, client: WahooClient) -> None:
        """Test the response Wahoo SYSTM actually sends for a wrong email or password."""
        login_response = {
            "loginUser": {
                "status": "GeneralError",
                "message": "Bad Username/Password",
                "token": None,
                "user": None,
            }
        }

        with patch.object(client._client, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = mock_response(login_response)

            with pytest.raises(InvalidCredentialsError, match="Bad Username/Password"):
                await client.authenticate("test@example.com", "wrong-password")

            assert client._token is None

    @pytest.mark.parametrize("message", ["Service temporarily unavailable", None])
    async def test_authenticate_general_error(
        self, client: WahooClient, message: str | None
    ) -> None:
        """Test a "GeneralError" that doesn't say the email or password is wrong."""
        login_response = {
            "loginUser": {
                "status": "GeneralError",
                "message": message,
                "token": None,
                "user": None,
            }
        }

        with patch.object(client._client, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = mock_response(login_response)

            with pytest.raises(AuthenticationError, match=message or "Unknown error") as exc_info:
                await client.authenticate("test@example.com", "password")

            assert not isinstance(exc_info.value, InvalidCredentialsError)
            assert client._token is None

    async def test_authenticate_success_without_token(self, client: WahooClient) -> None:
        """Test a successful status that somehow carries no token."""
        login_response = {"loginUser": {"status": "Success", "token": None, "user": None}}

        with patch.object(client._client, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = mock_response(login_response)

            with pytest.raises(AuthenticationError, match="no token") as exc_info:
                await client.authenticate("test@example.com", "password")

            assert not isinstance(exc_info.value, InvalidCredentialsError)
            assert client._token is None

    async def test_authenticate_graphql_error(self, client: WahooClient) -> None:
        """Test authentication with GraphQL error."""
        with patch.object(client._client, "post", new_callable=AsyncMock) as mock_post:
            mock_post.return_value = mock_error_response([{"message": "Rate limit exceeded"}])

            with pytest.raises(AuthenticationError) as exc_info:
                await client.authenticate("test@example.com", "password")

            assert "Rate limit exceeded" in str(exc_info.value)
            assert not isinstance(exc_info.value, InvalidCredentialsError)

    async def test_require_auth_without_token(self, client: WahooClient) -> None:
        """Test that methods requiring auth fail without authentication."""
        with pytest.raises(AuthenticationError) as exc_info:
            await client.get_calendar("2024-01-01", "2024-01-31")

        assert "Not authenticated" in str(exc_info.value)


# =============================================================================
# Calendar Tests
# =============================================================================


class TestGetCalendar:
    """Tests for get_calendar method."""

    async def test_get_calendar_success(self, authenticated_client: WahooClient) -> None:
        """Test fetching calendar items."""
        calendar_response = {
            "userPlan": [
                {
                    "day": 1,
                    "plannedDate": "2024-01-15",
                    "rank": 1,
                    "agendaId": "agenda123",
                    "status": "scheduled",
                    "type": "workout",
                    "prospects": [
                        {
                            "type": "workout",
                            "name": "Nine Hammers",
                            "compatibility": "full",
                            "description": "A classic",
                            "style": "endurance",
                            "intensity": {
                                "master": 4,
                                "nm": 3,
                                "ac": 4,
                                "map": 4,
                                "ftp": 3,
                            },
                            "plannedDuration": 3600,
                            "durationType": "fixed",
                            "contentId": "content1",
                            "workoutId": "workout1",
                        }
                    ],
                    "plan": {
                        "id": "plan1",
                        "name": "Base Training",
                        "color": "#FF0000",
                        "description": "Base building",
                        "category": "endurance",
                    },
                }
            ]
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(calendar_response)

            items = await authenticated_client.get_calendar("2024-01-01", "2024-01-31")

            assert len(items) == 1
            assert items[0].agenda_id == "agenda123"
            assert items[0].planned_date == "2024-01-15"
            prospects = items[0].prospects
            assert prospects is not None
            assert prospects[0].name == "Nine Hammers"

    async def test_get_calendar_empty(self, authenticated_client: WahooClient) -> None:
        """Test fetching empty calendar."""
        calendar_response = {"userPlan": []}

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(calendar_response)

            items = await authenticated_client.get_calendar("2024-01-01", "2024-01-31")

            assert len(items) == 0


# =============================================================================
# Workout Details Tests
# =============================================================================


class TestGetWorkoutDetails:
    """Tests for get_workout_details method."""

    async def test_fractional_graph_trigger_times(self, authenticated_client: WahooClient) -> None:
        """Full Frontal's graph has triggers between whole seconds; they read as whole ones."""
        workouts_response = {
            "workouts": [
                {
                    "id": "dRcyg09t6K",
                    "name": "Full Frontal",
                    "sport": "Cycling",
                    "durationSeconds": 3535,
                    "graphTriggers": [
                        {"time": 0, "value": 0.5, "type": "FTP"},
                        {"time": 1200, "value": 0.4, "type": "FTP"},
                        {"time": 1223.96, "value": 1.05, "type": "MAP"},
                        {"time": 1823.96, "value": 0.4, "type": "FTP"},
                        {"time": 3535.08, "value": 0, "type": "FTP"},
                    ],
                }
            ]
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(workouts_response)

            details = await authenticated_client.get_workout_details("dRcyg09t6K")

        assert details.graph_triggers is not None
        assert [t.time for t in details.graph_triggers] == [0, 1200, 1224, 1824, 3535]
        assert [t.value for t in details.graph_triggers] == [0.5, 0.4, 1.05, 0.4, 0]


# =============================================================================
# Workout Library Tests
# =============================================================================


class TestGetWorkoutLibrary:
    """Tests for get_workout_library method."""

    async def test_get_library_no_filters(self, authenticated_client: WahooClient) -> None:
        """Test fetching library without filters."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "Nine Hammers",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",  # Sufferfest ID
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout1",
                        "metrics": {
                            "tss": 95,
                            "intensityFactor": 0.85,
                            "ratings": {"nm": 3, "ac": 4, "map": 4, "ftp": 3},
                        },
                    },
                    {
                        "id": "content2",
                        "name": "Yoga Session",
                        "mediaType": "video",
                        "channel": "y11gocEkS1",  # Inspiration ID
                        "workoutType": "Yoga",
                        "category": "recovery",
                        "level": "beginner",
                        "duration": 1800,
                        "workoutId": "workout2",
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_workout_library()

            assert len(content) == 2
            # Channel IDs should be converted to names
            assert content[0].channel == "The Sufferfest"
            assert content[1].channel == "Inspiration"

    async def test_get_library_with_sport_filter(self, authenticated_client: WahooClient) -> None:
        """Test filtering by sport type."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "Nine Hammers",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout1",
                    },
                    {
                        "id": "content2",
                        "name": "Yoga Session",
                        "mediaType": "video",
                        "channel": "y11gocEkS1",
                        "workoutType": "Yoga",
                        "category": "recovery",
                        "level": "beginner",
                        "duration": 1800,
                        "workoutId": "workout2",
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_workout_library({"sport": "Cycling"})

            assert len(content) == 1
            assert content[0].name == "Nine Hammers"

    async def test_get_library_with_duration_filter(
        self, authenticated_client: WahooClient
    ) -> None:
        """Test filtering by duration range."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "Short Workout",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 1800,  # 30 min
                        "workoutId": "workout1",
                    },
                    {
                        "id": "content2",
                        "name": "Long Workout",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "endurance",
                        "level": "intermediate",
                        "duration": 5400,  # 90 min
                        "workoutId": "workout2",
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_workout_library(
                {"min_duration": 45, "max_duration": 120}  # 45-120 minutes
            )

            assert len(content) == 1
            assert content[0].name == "Long Workout"

    async def test_get_library_with_tss_filter(self, authenticated_client: WahooClient) -> None:
        """Test filtering by TSS range."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "Easy Ride",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "recovery",
                        "level": "beginner",
                        "duration": 1800,
                        "workoutId": "workout1",
                        "metrics": {"tss": 30, "intensityFactor": 0.5, "ratings": None},
                    },
                    {
                        "id": "content2",
                        "name": "Hard Ride",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout2",
                        "metrics": {
                            "tss": 95,
                            "intensityFactor": 0.85,
                            "ratings": {"nm": 3, "ac": 4, "map": 4, "ftp": 3},
                        },
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_workout_library(
                {"min_tss": 50, "max_tss": 100}
            )

            assert len(content) == 1
            assert content[0].name == "Hard Ride"

    async def test_get_library_with_search(self, authenticated_client: WahooClient) -> None:
        """Test searching by name."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "Nine Hammers",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout1",
                    },
                    {
                        "id": "content2",
                        "name": "The Shovel",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "endurance",
                        "level": "intermediate",
                        "duration": 5400,
                        "workoutId": "workout2",
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_workout_library({"search": "hammer"})

            assert len(content) == 1
            assert content[0].name == "Nine Hammers"

    async def test_get_library_with_sorting(self, authenticated_client: WahooClient) -> None:
        """Test sorting results."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "B Workout",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout1",
                    },
                    {
                        "id": "content2",
                        "name": "A Workout",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "endurance",
                        "level": "intermediate",
                        "duration": 1800,
                        "workoutId": "workout2",
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            # Sort by name ascending (default)
            content = await authenticated_client.get_workout_library(
                {"sort_by": "name", "sort_direction": "asc"}
            )
            assert content[0].name == "A Workout"

            # Sort by duration descending
            content = await authenticated_client.get_workout_library(
                {"sort_by": "duration", "sort_direction": "desc"}
            )
            assert content[0].name == "B Workout"

    async def test_get_library_with_limit(self, authenticated_client: WahooClient) -> None:
        """Test limiting results."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": f"content{i}",
                        "name": f"Workout {i}",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": f"workout{i}",
                    }
                    for i in range(10)
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_workout_library({"limit": 3})

            assert len(content) == 3


class TestGetCyclingWorkouts:
    """Tests for get_cycling_workouts method."""

    async def test_get_cycling_workouts_basic(self, authenticated_client: WahooClient) -> None:
        """Test fetching cycling workouts."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "Nine Hammers",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout1",
                    },
                    {
                        "id": "content2",
                        "name": "Yoga Session",
                        "mediaType": "video",
                        "channel": "y11gocEkS1",
                        "workoutType": "Yoga",
                        "category": "recovery",
                        "level": "beginner",
                        "duration": 1800,
                        "workoutId": "workout2",
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            content = await authenticated_client.get_cycling_workouts()

            assert len(content) == 1
            assert content[0].name == "Nine Hammers"
            assert content[0].workout_type == "Cycling"

    async def test_get_cycling_workouts_four_dp_focus(
        self, authenticated_client: WahooClient
    ) -> None:
        """Test filtering by 4DP focus."""
        library_response = {
            "library": {
                "content": [
                    {
                        "id": "content1",
                        "name": "High MAP Workout",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "threshold",
                        "level": "advanced",
                        "duration": 3600,
                        "workoutId": "workout1",
                        "metrics": {
                            "tss": 95,
                            "intensityFactor": 0.85,
                            "ratings": {"nm": 2, "ac": 3, "map": 5, "ftp": 3},
                        },
                    },
                    {
                        "id": "content2",
                        "name": "FTP Builder",
                        "mediaType": "video",
                        "channel": "MvDmhsvEBR",
                        "workoutType": "Cycling",
                        "category": "endurance",
                        "level": "intermediate",
                        "duration": 5400,
                        "workoutId": "workout2",
                        "metrics": {
                            "tss": 80,
                            "intensityFactor": 0.75,
                            "ratings": {"nm": 1, "ac": 2, "map": 2, "ftp": 5},
                        },
                    },
                ],
                "sports": [],
                "channels": [],
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(library_response)

            # Filter for MAP focus (rating >= 4)
            content = await authenticated_client.get_cycling_workouts({"four_dp_focus": "MAP"})

            assert len(content) == 1
            assert content[0].name == "High MAP Workout"

            # Filter for FTP focus
            content = await authenticated_client.get_cycling_workouts({"four_dp_focus": "FTP"})

            assert len(content) == 1
            assert content[0].name == "FTP Builder"


# =============================================================================
# Schedule/Reschedule/Remove Workout Tests
# =============================================================================


class TestNoonOn:
    """Tests for the moment sent to schedule a workout on a date."""

    @pytest.mark.parametrize(
        "time_zone",
        [
            "UTC",
            "America/Los_Angeles",
            "Europe/Lisbon",
            "Etc/GMT+12",  # UTC-12
            "Pacific/Kiritimati",  # UTC+14
        ],
    )
    @pytest.mark.parametrize("day", ["2026-12-29", "2026-07-01", "2026-03-08"])
    def test_is_on_that_date_in_the_time_zone(self, day: str, time_zone: str) -> None:
        moment = datetime.fromisoformat(_noon_on(day, time_zone))

        assert moment.astimezone(ZoneInfo(time_zone)).date().isoformat() == day

    def test_format(self) -> None:
        assert _noon_on("2026-12-29", "America/Los_Angeles") == "2026-12-29T20:00:00.000Z"

    @pytest.mark.parametrize("time_zone", ["Mars/Olympus_Mons", "America", "", "../etc"])
    def test_unknown_time_zone(self, time_zone: str) -> None:
        with pytest.raises(ValueError, match="Unknown time zone"):
            _noon_on("2026-12-29", time_zone)

    def test_invalid_date(self) -> None:
        with pytest.raises(ValueError, match=r"2026-02-30|day is out of range"):
            _noon_on("2026-02-30", "UTC")


class TestScheduleWorkout:
    """Tests for schedule_workout method."""

    async def test_schedule_workout_success(self, authenticated_client: WahooClient) -> None:
        """Test successfully scheduling a workout."""
        add_response = {
            "addAgenda": {
                "status": "success",
                "message": None,
                "agendaId": "new-agenda-123",
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(add_response)

            agenda_id = await authenticated_client.schedule_workout(
                "content123", "2024-02-15", "Europe/Lisbon"
            )

            assert agenda_id == "new-agenda-123"

            # Verify request body
            call_args = mock_post.call_args
            body = call_args.kwargs["json"]
            assert body["variables"]["contentId"] == "content123"
            assert body["variables"]["date"] == "2024-02-15T12:00:00.000Z"
            assert body["variables"]["timeZone"] == "Europe/Lisbon"

    async def test_schedule_workout_failure(self, authenticated_client: WahooClient) -> None:
        """Test scheduling failure."""
        add_response = {
            "addAgenda": {
                "status": "error",
                "message": "Content not found",
                "agendaId": "",
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(add_response)

            with pytest.raises(WahooAPIError) as exc_info:
                await authenticated_client.schedule_workout("invalid-content", "2024-02-15")

            assert "Content not found" in str(exc_info.value)


class TestRescheduleWorkout:
    """Tests for reschedule_workout method."""

    async def test_reschedule_workout_success(self, authenticated_client: WahooClient) -> None:
        """Test successfully rescheduling a workout."""
        move_response = {"moveAgenda": {"status": "success"}}

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(move_response)

            await authenticated_client.reschedule_workout(
                "agenda123", "2024-02-20", "America/New_York"
            )

            # Verify request body
            call_args = mock_post.call_args
            body = call_args.kwargs["json"]
            assert body["variables"]["agendaId"] == "agenda123"
            assert body["variables"]["date"] == "2024-02-20T17:00:00.000Z"
            assert body["variables"]["timeZone"] == "America/New_York"

    async def test_reschedule_workout_failure(self, authenticated_client: WahooClient) -> None:
        """Test rescheduling failure."""
        move_response = {"moveAgenda": {"status": "error"}}

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(move_response)

            with pytest.raises(WahooAPIError) as exc_info:
                await authenticated_client.reschedule_workout("agenda123", "2024-02-20")

            assert "Failed to reschedule" in str(exc_info.value)


class TestGetPlannedDate:
    """Tests for get_planned_date method."""

    @pytest.mark.parametrize(
        ("agenda", "expected"),
        [
            ({"plannedDate": "2026-12-29T00:00:00.000Z"}, "2026-12-29T00:00:00.000Z"),
            (None, None),
        ],
    )
    async def test_get_planned_date(
        self,
        authenticated_client: WahooClient,
        agenda: dict[str, str] | None,
        expected: str | None,
    ) -> None:
        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response({"agenda": agenda})

            assert await authenticated_client.get_planned_date("agenda123") == expected

            body = mock_post.call_args.kwargs["json"]
            assert body["variables"] == {"agendaId": "agenda123"}


class TestRemoveWorkout:
    """Tests for remove_workout method."""

    async def test_remove_workout_success(self, authenticated_client: WahooClient) -> None:
        """Test successfully removing a workout."""
        delete_response = {"deleteAgenda": {"status": "success"}}

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(delete_response)

            await authenticated_client.remove_workout("agenda123")

            # Verify request body
            call_args = mock_post.call_args
            body = call_args.kwargs["json"]
            assert body["variables"]["agendaId"] == "agenda123"

    async def test_remove_workout_failure(self, authenticated_client: WahooClient) -> None:
        """Test removal failure."""
        delete_response = {"deleteAgenda": {"status": "error"}}

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(delete_response)

            with pytest.raises(WahooAPIError) as exc_info:
                await authenticated_client.remove_workout("agenda123")

            assert "Failed to remove" in str(exc_info.value)


# =============================================================================
# Rider Profile Tests
# =============================================================================


class TestGetRiderProfile:
    """Tests for get_rider_profile method."""

    async def test_get_current_profile_after_auth(self, authenticated_client: WahooClient) -> None:
        """Test getting current profile after authentication."""
        from wahoo_systm_mcp.client.models import RiderProfile

        authenticated_client._rider_profile = RiderProfile(nm=850, ac=420, map=310, ftp=260)

        profile = await authenticated_client.get_current_profile()

        assert profile is not None
        assert profile.nm == 850
        assert profile.ftp == 260

    async def test_get_current_profile_none(self, authenticated_client: WahooClient) -> None:
        """Test fetching current profile when not cached."""
        authenticated_client._rider_profile = None

        response = {
            "impersonateUser": {
                "status": "Success",
                "message": None,
                "user": {
                    "profiles": {"riderProfile": {"nm": 850, "ac": 420, "map": 310, "ftp": 260}},
                },
                "token": "new-token-xyz",
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(response)
            profile = await authenticated_client.get_current_profile()

        assert profile is not None
        assert profile.ftp == 260
        assert authenticated_client._token == "new-token-xyz"


class TestGetLatestTestProfile:
    """Tests for get_latest_test_profile method."""

    async def test_get_enhanced_profile_success(self, authenticated_client: WahooClient) -> None:
        """Test getting enhanced rider profile."""
        test_response = {
            "mostRecentTest": {
                "status": "success",
                "message": None,
                "fitnessTestRidden": True,
                "riderType": {
                    "name": "Attacker",
                    "description": "Strong attacks",
                    "icon": "attacker.png",
                },
                "riderWeakness": {
                    "name": "Sprinter",
                    "description": "Sprint focused",
                    "weaknessSummary": "Low endurance",
                    "weaknessDescription": "Struggles on long climbs",
                    "strengthName": "Sprint",
                    "strengthDescription": "Explosive power",
                    "strengthSummary": "Great sprinter",
                },
                "power5s": {"status": "ok", "graphValue": 85, "value": 850},
                "power1m": {"status": "ok", "graphValue": 80, "value": 420},
                "power5m": {"status": "ok", "graphValue": 75, "value": 310},
                "power20m": {"status": "ok", "graphValue": 70, "value": 260},
                "lactateThresholdHeartRate": 168,
                "startTime": "2024-01-01T10:00:00Z",
                "endTime": "2024-01-01T11:00:00Z",
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(test_response)

            profile = await authenticated_client.get_latest_test_profile()

            assert profile is not None
            assert profile.nm == 850
            assert profile.ftp == 260
            assert profile.rider_type.name == "Attacker"
            assert profile.lactate_threshold_heart_rate == 168
            assert len(profile.heart_rate_zones) == 5
            assert profile.heart_rate_zones[0].name == "Recovery"

    async def test_get_enhanced_profile_no_test(self, authenticated_client: WahooClient) -> None:
        """Test getting enhanced profile when no test has been ridden."""
        test_response = {
            "mostRecentTest": {
                "status": "success",
                "message": None,
                "fitnessTestRidden": False,
                "riderType": {"name": "", "description": "", "icon": ""},
                "riderWeakness": {
                    "name": "",
                    "description": "",
                    "weaknessSummary": "",
                    "weaknessDescription": "",
                    "strengthName": "",
                    "strengthDescription": "",
                    "strengthSummary": "",
                },
                "power5s": {"status": "none", "graphValue": 0, "value": 0},
                "power1m": {"status": "none", "graphValue": 0, "value": 0},
                "power5m": {"status": "none", "graphValue": 0, "value": 0},
                "power20m": {"status": "none", "graphValue": 0, "value": 0},
                "lactateThresholdHeartRate": 0,
                "startTime": "",
                "endTime": "",
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(test_response)

            profile = await authenticated_client.get_latest_test_profile()

            assert profile is None


# =============================================================================
# Fitness Test History Tests
# =============================================================================


class TestGetFitnessTestHistory:
    """Tests for get_fitness_test_history method."""

    async def test_get_history_success(self, authenticated_client: WahooClient) -> None:
        """Test fetching fitness test history."""
        response = {
            "getWorkoutActivities": {
                "activities": [
                    {
                        "id": "test1",
                        "name": "Full Frontal",
                        "completedDate": "2024-01-10T10:00:00Z",
                        "durationSeconds": 4200,
                        "distanceKm": 35.5,
                        "tss": 110,
                        "intensityFactor": 0.92,
                        "workoutId": FULL_FRONTAL_ID,
                        "testResults": {
                            "power5s": {"status": "ok", "graphValue": 85, "value": 850},
                            "power1m": {"status": "ok", "graphValue": 80, "value": 420},
                            "power5m": {"status": "ok", "graphValue": 75, "value": 310},
                            "power20m": {"status": "ok", "graphValue": 70, "value": 260},
                            "lactateThresholdHeartRate": 168,
                            "riderType": {
                                "name": "Attacker",
                                "description": "Strong",
                                "icon": "a.png",
                            },
                        },
                    },
                    {
                        "id": "test2",
                        "name": "Half Monty",
                        "completedDate": "2024-01-05T10:00:00Z",
                        "durationSeconds": 2400,
                        "distanceKm": 20.0,
                        "tss": 60,
                        "intensityFactor": 0.75,
                        "workoutId": HALF_MONTY_ID,
                        "testResults": {
                            "power5s": {"status": "ok", "graphValue": 80, "value": 800},
                            "power1m": {"status": "ok", "graphValue": 75, "value": 400},
                            "power5m": {"status": "ok", "graphValue": 70, "value": 300},
                            "power20m": {"status": "ok", "graphValue": 65, "value": 250},
                            "lactateThresholdHeartRate": 165,
                            "riderType": {
                                "name": "Rouleur",
                                "description": "Balanced",
                                "icon": "r.png",
                            },
                        },
                    },
                ],
                "count": 2,
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(response)

            results, total = await authenticated_client.get_fitness_test_history()

            assert len(results) == 2
            assert total == 2
            assert results[0].name == "Full Frontal"
            assert results[0].test_results is not None
            assert results[0].test_results.power_5s.value == 850
            assert results[1].name == "Half Monty"

            # Verify correct query variables
            call_args = mock_post.call_args
            body = call_args.kwargs["json"]
            assert body["operationName"] == "GetWorkoutActivities"
            assert FULL_FRONTAL_ID in body["variables"]["workoutIds"]
            assert HALF_MONTY_ID in body["variables"]["workoutIds"]

    async def test_get_history_empty(self, authenticated_client: WahooClient) -> None:
        """Test fetching empty fitness test history."""
        response = {
            "getWorkoutActivities": {
                "activities": [],
                "count": 0,
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(response)

            results, total = await authenticated_client.get_fitness_test_history()

            assert len(results) == 0
            assert total == 0

    async def test_get_history_pagination(self, authenticated_client: WahooClient) -> None:
        """Test pagination parameters are passed correctly."""
        response = {
            "getWorkoutActivities": {
                "activities": [
                    {
                        "id": "test1",
                        "name": "Test 1",
                        "completedDate": "2024-02-01T10:00:00Z",
                        "durationSeconds": 3600,
                        "distanceKm": 30.0,
                        "tss": 80,
                        "intensityFactor": 0.85,
                        "workoutId": FULL_FRONTAL_ID,
                        "testResults": {
                            "power5s": {"status": "ok", "graphValue": 80, "value": 800},
                            "power1m": {"status": "ok", "graphValue": 75, "value": 400},
                            "power5m": {"status": "ok", "graphValue": 70, "value": 300},
                            "power20m": {"status": "ok", "graphValue": 65, "value": 250},
                            "lactateThresholdHeartRate": 165,
                            "riderType": {"name": "R", "description": "D", "icon": "i"},
                        },
                    },
                ],
                "count": 5,
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(response)

            # Request page 2 with page_size 10
            results, total = await authenticated_client.get_fitness_test_history(
                page=2, page_size=10
            )

            # Verify pagination parameters passed correctly
            call_args = mock_post.call_args
            body = call_args.kwargs["json"]
            assert body["variables"]["pageInformation"]["page"] == 2
            assert body["variables"]["pageInformation"]["pageSize"] == 10

            # Results should match response
            assert total == 5
            assert len(results) == 1


class TestGetFitnessTestDetails:
    """Tests for get_fitness_test_details method."""

    async def test_get_details_success(self, authenticated_client: WahooClient) -> None:
        """Test fetching fitness test details."""
        activity_response = {
            "activity": {
                "id": "test1",
                "name": "Full Frontal",
                "completedDate": "2024-01-10T10:00:00Z",
                "durationSeconds": 4200,
                "distanceKm": 35.5,
                "tss": 110,
                "intensityFactor": 0.92,
                "notes": "Felt strong",
                "testResults": {
                    "power5s": {"status": "ok", "graphValue": 85, "value": 850},
                    "power1m": {"status": "ok", "graphValue": 80, "value": 420},
                    "power5m": {"status": "ok", "graphValue": 75, "value": 310},
                    "power20m": {"status": "ok", "graphValue": 70, "value": 260},
                    "lactateThresholdHeartRate": 168,
                    "riderType": {
                        "name": "Attacker",
                        "description": "Strong",
                        "icon": "a.png",
                    },
                },
                "profile": {"nm": 850, "ac": 420, "map": 310, "ftp": 260},
                "power": [100, 150, 200, 250],
                "cadence": [80, 85, 90, 95],
                "heartRate": [120, 140, 160, 170],
                "powerBests": [
                    {"duration": 5, "value": 850},
                    {"duration": 60, "value": 420},
                ],
                "analysis": "Great test performance",
            }
        }

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(activity_response)

            details = await authenticated_client.get_fitness_test_details("test1")

            assert details.id == "test1"
            assert details.name == "Full Frontal"
            assert details.notes == "Felt strong"
            power = details.power
            assert power is not None
            assert len(power) == 4
            power_bests = details.power_bests
            assert power_bests is not None
            assert len(power_bests) == 2
            profile = details.profile
            assert profile is not None
            assert profile.ftp == 260


# =============================================================================
# Error Handling Tests
# =============================================================================


class TestErrorHandling:
    """Tests for error handling."""

    async def test_http_error(self, authenticated_client: WahooClient) -> None:
        """Test handling HTTP errors."""
        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_http_error_response(500, "Internal Server Error")

            with pytest.raises(WahooAPIError) as exc_info:
                await authenticated_client.get_calendar("2024-01-01", "2024-01-31")

            assert exc_info.value.status_code == 500

    async def test_graphql_error(self, authenticated_client: WahooClient) -> None:
        """Test handling GraphQL errors."""
        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_error_response([{"message": "Invalid query"}])

            with pytest.raises(WahooAPIError) as exc_info:
                await authenticated_client.get_calendar("2024-01-01", "2024-01-31")

            assert "Invalid query" in str(exc_info.value)

    async def test_workout_not_found(self, authenticated_client: WahooClient) -> None:
        """Test handling workout not found."""
        workouts_response = {"workouts": []}

        with patch.object(
            authenticated_client._client, "post", new_callable=AsyncMock
        ) as mock_post:
            mock_post.return_value = mock_response(workouts_response)
            authenticated_client.get_workout_library = AsyncMock(return_value=[])

            with pytest.raises(WahooAPIError) as exc_info:
                await authenticated_client.get_workout_details("nonexistent")

            assert "not found" in str(exc_info.value)


# =============================================================================
# Client Lifecycle Tests
# =============================================================================


class TestClientLifecycle:
    """Tests for client lifecycle management."""

    async def test_close_client(self, client: WahooClient) -> None:
        """Test closing the client."""
        with patch.object(client._client, "aclose", new_callable=AsyncMock) as mock_close:
            await client.close()
            mock_close.assert_called_once()

    def test_channel_id_mapping(self) -> None:
        """Test channel ID to name mapping is complete."""
        assert len(CHANNEL_ID_TO_NAME) == 9
        assert "MvDmhsvEBR" in CHANNEL_ID_TO_NAME
        assert CHANNEL_ID_TO_NAME["MvDmhsvEBR"] == "The Sufferfest"


class TestClientConfigFromEnv:
    """Tests for ClientConfig.from_env."""

    def test_uses_env_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("WAHOO_APP_VERSION", "9.9.9-test")
        monkeypatch.setenv("WAHOO_INSTALL_ID", "install-123")
        monkeypatch.setenv("WAHOO_LOCALE", "pt")

        config = ClientConfig.from_env()

        assert config.app_version == "9.9.9-test"
        assert config.install_id == "install-123"
        assert config.default_locale == "pt"
        assert config.api_url == DEFAULT_API_URL
        assert config.app_platform == DEFAULT_APP_PLATFORM
        assert config.timeout == DEFAULT_TIMEOUT

    def test_uses_defaults_when_env_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("WAHOO_APP_VERSION", raising=False)
        monkeypatch.delenv("WAHOO_INSTALL_ID", raising=False)
        monkeypatch.delenv("WAHOO_LOCALE", raising=False)

        config = ClientConfig.from_env()

        assert config.app_version == DEFAULT_APP_VERSION
        assert config.install_id is None
        assert config.default_locale == DEFAULT_LOCALE
