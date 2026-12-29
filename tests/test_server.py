"""Tests for FastMCP server tools."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import StaticTokenVerifier

from wahoo_systm_mcp.client import WahooAPIError
from wahoo_systm_mcp.client.models import (
    EnhancedRiderProfile,
    FitnessTestDetails,
    FitnessTestResult,
    LibraryContent,
    UserPlanItem,
    WorkoutDetails,
)
from wahoo_systm_mcp.server import create_server, mcp
from wahoo_systm_mcp.server.lifecycle import StaticClient, app_lifespan
from wahoo_systm_mcp.tools.calendar import (
    get_calendar,
    remove_workout,
    reschedule_workout,
    schedule_workout,
)
from wahoo_systm_mcp.tools.library import (
    get_cycling_workouts,
    get_workout_details,
    get_workouts,
)
from wahoo_systm_mcp.tools.profile import (
    _format_date,
    _format_duration,
    get_fitness_test_details,
    get_fitness_test_history,
    get_rider_profile,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from fastmcp import FastMCP

    from wahoo_systm_mcp.server import ClientSource

# =============================================================================
# Test Fixtures
# =============================================================================


@pytest.fixture
def mock_client() -> MagicMock:
    """Create a mock WahooClient."""
    return MagicMock()


@pytest.fixture
def mock_context(mock_client: MagicMock) -> MagicMock:
    """Create a mock Context with client in lifespan_context."""
    ctx = MagicMock()
    ctx.lifespan_context = {"clients": StaticClient(mock_client)}
    return ctx


@pytest.fixture
def sample_user_plan_item() -> UserPlanItem:
    """Create a sample UserPlanItem for testing."""
    return UserPlanItem.model_validate(
        {
            "day": 1,
            "plannedDate": "2024-01-15",
            "rank": 1,
            "agendaId": "agenda123",
            "status": "scheduled",
            "type": "workout",
            "prospects": [],
            "plan": {
                "id": "plan1",
                "name": "Base Training",
                "color": "#FF0000",
                "description": "Base building",
                "category": "endurance",
            },
        }
    )


@pytest.fixture
def sample_library_content() -> LibraryContent:
    """Create a sample LibraryContent for testing."""
    return LibraryContent.model_validate(
        {
            "id": "content1",
            "name": "Nine Hammers",
            "mediaType": "video",
            "channel": "The Sufferfest",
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
        }
    )


@pytest.fixture
def sample_workout_details() -> WorkoutDetails:
    """Create a sample WorkoutDetails for testing."""
    return WorkoutDetails.model_validate(
        {
            "id": "workout1",
            "name": "Nine Hammers",
            "sport": "cycling",
            "shortDescription": "A classic Sufferfest workout",
            "details": "Full details here",
            "level": "advanced",
            "durationSeconds": 3600,
            "equipment": [{"name": "Trainer", "description": "Smart trainer"}],
            "metrics": {
                "intensityFactor": 0.85,
                "tss": 95,
                "ratings": {"nm": 3, "ac": 4, "map": 4, "ftp": 3},
            },
            "graphTriggers": [{"time": 0, "value": 50, "type": "power"}],
        }
    )


@pytest.fixture
def sample_enhanced_profile() -> EnhancedRiderProfile:
    """Create a sample EnhancedRiderProfile for testing."""
    return EnhancedRiderProfile.model_validate(
        {
            "nm": 850,
            "ac": 420,
            "map": 310,
            "ftp": 260,
            "power5s": {"status": "ok", "graphValue": 85, "value": 850},
            "power1m": {"status": "ok", "graphValue": 80, "value": 420},
            "power5m": {"status": "ok", "graphValue": 75, "value": 310},
            "power20m": {"status": "ok", "graphValue": 70, "value": 260},
            "lactateThresholdHeartRate": 168,
            "heartRateZones": [
                {"zone": 1, "name": "Recovery", "min": 100, "max": 120},
                {"zone": 2, "name": "Endurance", "min": 120, "max": 140},
            ],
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
            "fitnessTestRidden": True,
            "startTime": "2024-01-01T10:00:00Z",
            "endTime": "2024-01-01T11:00:00Z",
        }
    )


@pytest.fixture
def sample_fitness_test_result() -> FitnessTestResult:
    """Create a sample FitnessTestResult for testing."""
    return FitnessTestResult.model_validate(
        {
            "id": "test1",
            "name": "Full Frontal",
            "completedDate": "2024-01-10T10:00:00Z",
            "durationSeconds": 4200,
            "distanceKm": 35.5,
            "tss": 110,
            "intensityFactor": 0.92,
            "testResults": {
                "power5s": {"status": "ok", "graphValue": 85, "value": 850},
                "power1m": {"status": "ok", "graphValue": 80, "value": 420},
                "power5m": {"status": "ok", "graphValue": 75, "value": 310},
                "power20m": {"status": "ok", "graphValue": 70, "value": 260},
                "lactateThresholdHeartRate": 168,
                "riderType": {
                    "name": "Attacker",
                    "description": "Strong",
                    "icon": "attacker.png",
                },
            },
        }
    )


@pytest.fixture
def sample_fitness_test_details() -> FitnessTestDetails:
    """Create a sample FitnessTestDetails for testing."""
    return FitnessTestDetails.model_validate(
        {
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
                    "icon": "attacker.png",
                },
            },
            "profile": {"nm": 850, "ac": 420, "map": 310, "ftp": 260},
            "power": [100, 150, 200],
            "cadence": [80, 85, 90],
            "heartRate": [120, 140, 160],
            "powerBests": [
                {"duration": 5, "value": 850},
                {"duration": 60, "value": 420},
            ],
            "analysis": '{"summary": "Great test"}',
        }
    )


# =============================================================================
# Helper Function Tests
# =============================================================================


class TestFormatDate:
    """Tests for _format_date helper."""

    def test_iso_date_with_z(self) -> None:
        result = _format_date("2024-01-15T10:30:00Z")
        assert result is not None
        assert "January" in result
        assert "15" in result
        assert "2024" in result

    def test_iso_date_with_offset(self) -> None:
        result = _format_date("2024-06-20T15:00:00+02:00")
        assert result is not None
        assert "June" in result
        assert "20" in result

    def test_invalid_date(self) -> None:
        result = _format_date("invalid-date")
        assert result is None


class TestFormatDuration:
    """Tests for _format_duration helper."""

    def test_hours_and_minutes(self) -> None:
        assert _format_duration(3900) == "1h 5m"

    def test_only_minutes(self) -> None:
        assert _format_duration(1800) == "30m"

    def test_exact_hour(self) -> None:
        assert _format_duration(3600) == "1h 0m"


# =============================================================================
# Lifespan Tests
# =============================================================================


class TestAppLifespan:
    """Tests for app_lifespan credential checks."""

    @pytest.mark.asyncio
    async def test_missing_credentials_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("WAHOO_USERNAME", raising=False)
        monkeypatch.delenv("WAHOO_PASSWORD", raising=False)

        with pytest.raises(KeyError):
            async with app_lifespan(MagicMock()):
                pass

    async def test_shares_one_signed_in_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("WAHOO_USERNAME", "rider@example.com")
        monkeypatch.setenv("WAHOO_PASSWORD", "password")
        client = MagicMock(authenticate=AsyncMock(), close=AsyncMock())

        with patch("wahoo_systm_mcp.server.lifecycle.WahooClient", return_value=client):
            async with app_lifespan(MagicMock()) as context:
                assert await context["clients"].get() is client
                assert await context["clients"].get() is client
                client.close.assert_not_awaited()

        client.authenticate.assert_awaited_once_with("rider@example.com", "password")
        client.close.assert_awaited_once_with()

    async def test_closes_the_client_when_sign_in_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WAHOO_USERNAME", "rider@example.com")
        monkeypatch.setenv("WAHOO_PASSWORD", "wrong-password")
        client = MagicMock(
            authenticate=AsyncMock(side_effect=RuntimeError("sign-in failed")),
            close=AsyncMock(),
        )

        with (
            patch("wahoo_systm_mcp.server.lifecycle.WahooClient", return_value=client),
            pytest.raises(RuntimeError, match="sign-in failed"),
        ):
            async with app_lifespan(MagicMock()):
                pass

        client.close.assert_awaited_once_with()


class TestCreateServer:
    """Tests for the create_server factory."""

    async def test_registers_the_same_tools_as_the_default_server(self) -> None:
        names = {tool.name for tool in await create_server().list_tools()}

        assert names
        assert names == {tool.name for tool in await mcp.list_tools()}

    async def test_client_is_looked_up_for_each_request(self) -> None:
        """A custom source can serve a different account on each tool call."""
        alice = MagicMock(remove_workout=AsyncMock())
        bob = MagicMock(remove_workout=AsyncMock())
        source = MagicMock(get=AsyncMock(side_effect=[alice, bob]))

        @asynccontextmanager
        async def lifespan(_server: FastMCP) -> AsyncGenerator[dict[str, ClientSource], None]:
            yield {"clients": source}

        async with Client(create_server(lifespan=lifespan)) as session:
            await session.call_tool("remove_workout", {"agenda_id": "a1"})
            await session.call_tool("remove_workout", {"agenda_id": "b1"})

        alice.remove_workout.assert_awaited_once_with("a1")
        bob.remove_workout.assert_awaited_once_with("b1")

    def test_passes_auth_to_the_server(self) -> None:
        auth = StaticTokenVerifier({"token": {"client_id": "test", "scopes": []}})

        assert create_server(auth=auth).auth is auth
        assert create_server().auth is None


# =============================================================================
# Calendar Tool Tests
# =============================================================================


class TestGetCalendar:
    """Tests for get_calendar tool."""

    async def test_returns_calendar_items(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_user_plan_item: UserPlanItem,
    ) -> None:
        mock_client.get_calendar = AsyncMock(return_value=[sample_user_plan_item])

        result = await get_calendar(mock_context, "2024-01-01", "2024-01-31")

        mock_client.get_calendar.assert_called_once_with("2024-01-01", "2024-01-31", "UTC")
        assert len(result) == 1
        assert result[0].agenda_id == "agenda123"

    async def test_returns_numeric_compatibility(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        """SYSTM sends prospect compatibility as a number; the tool passes it on as one."""
        item = UserPlanItem.model_validate(
            {
                "agendaId": "agenda123",
                "prospects": [{"type": "Cycling", "name": "Nine Hammers", "compatibility": 100}],
            }
        )
        mock_client.get_calendar = AsyncMock(return_value=[item])

        result = await get_calendar(mock_context, "2026-12-07", "2026-12-13")

        prospects = result[0].prospects
        assert prospects is not None
        assert prospects[0].compatibility == 100
        assert result[0].model_dump(mode="json")["prospects"][0]["compatibility"] == 100

    async def test_returns_empty_list(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.get_calendar = AsyncMock(return_value=[])

        result = await get_calendar(mock_context, "2024-01-01", "2024-01-31")

        assert result == []


class TestScheduleWorkout:
    """Tests for schedule_workout tool."""

    async def test_schedules_workout(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.schedule_workout = AsyncMock(return_value="new-agenda-id")
        mock_client.get_planned_date = AsyncMock(return_value="2024-01-15T00:00:00.000Z")

        result = await schedule_workout(mock_context, "content123", "2024-01-15", "Europe/Lisbon")

        mock_client.schedule_workout.assert_called_once_with(
            "content123", "2024-01-15", "Europe/Lisbon"
        )
        assert result.success is True
        assert result.agenda_id == "new-agenda-id"
        assert result.time_zone == "Europe/Lisbon"
        assert result.planned_date == "2024-01-15T00:00:00.000Z"

    async def test_default_timezone(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.schedule_workout = AsyncMock(return_value="agenda-id")
        mock_client.get_planned_date = AsyncMock(return_value="2024-01-15T00:00:00.000Z")

        result = await schedule_workout(mock_context, "content123", "2024-01-15")

        mock_client.schedule_workout.assert_called_once_with("content123", "2024-01-15", "UTC")
        assert result.time_zone == "UTC"

    async def test_succeeds_when_date_cannot_be_read_back(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.schedule_workout = AsyncMock(return_value="agenda-id")
        mock_client.get_planned_date = AsyncMock(side_effect=WahooAPIError("timed out"))

        result = await schedule_workout(mock_context, "content123", "2024-01-15")

        assert result.success is True
        assert result.agenda_id == "agenda-id"
        assert result.planned_date is None


class TestRescheduleWorkout:
    """Tests for reschedule_workout tool."""

    async def test_reschedules_workout(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.reschedule_workout = AsyncMock(return_value=None)
        mock_client.get_planned_date = AsyncMock(return_value="2024-02-01T00:00:00.000Z")

        result = await reschedule_workout(
            mock_context, "agenda123", "2024-02-01", "America/New_York"
        )

        mock_client.reschedule_workout.assert_called_once_with(
            "agenda123", "2024-02-01", "America/New_York"
        )
        assert result.success is True
        assert result.new_date == "2024-02-01"
        assert result.planned_date == "2024-02-01T00:00:00.000Z"


class TestRemoveWorkout:
    """Tests for remove_workout tool."""

    async def test_removes_workout(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.remove_workout = AsyncMock(return_value=None)

        result = await remove_workout(mock_context, "agenda123")

        mock_client.remove_workout.assert_called_once_with("agenda123")
        assert result.success is True
        assert result.agenda_id == "agenda123"


# =============================================================================
# Workout Library Tool Tests
# =============================================================================


class TestGetWorkouts:
    """Tests for get_workouts tool."""

    async def test_returns_workouts_no_filters(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_library_content: LibraryContent,
    ) -> None:
        mock_client.get_workout_library = AsyncMock(return_value=[sample_library_content])

        result = await get_workouts(mock_context)

        mock_client.get_workout_library.assert_called_once_with({"limit": 50})
        assert result.total == 1
        assert result.workouts[0].name == "Nine Hammers"

    async def test_passes_filters(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.get_workout_library = AsyncMock(return_value=[])

        await get_workouts(
            mock_context,
            sport="Cycling",
            search="Hammers",
            min_duration=30,
            max_duration=60,
            min_tss=50,
            max_tss=100,
            channel="The Sufferfest",
            sort_by="tss",
            sort_direction="desc",
            limit=10,
        )

        call_args = mock_client.get_workout_library.call_args[0][0]
        assert call_args["sport"] == "Cycling"
        assert call_args["search"] == "Hammers"
        assert call_args["min_duration"] == 30
        assert call_args["max_duration"] == 60
        assert call_args["limit"] == 10


class TestGetCyclingWorkouts:
    """Tests for get_cycling_workouts tool."""

    async def test_returns_cycling_workouts(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_library_content: LibraryContent,
    ) -> None:
        mock_client.get_cycling_workouts = AsyncMock(return_value=[sample_library_content])

        result = await get_cycling_workouts(mock_context, four_dp_focus="FTP")

        call_args = mock_client.get_cycling_workouts.call_args[0][0]
        assert call_args["four_dp_focus"] == "FTP"
        assert result.total == 1


class TestGetWorkoutDetails:
    """Tests for get_workout_details tool."""

    async def test_returns_details(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_workout_details: WorkoutDetails,
    ) -> None:
        mock_client.get_workout_details = AsyncMock(return_value=sample_workout_details)

        result = await get_workout_details(mock_context, "workout1")

        mock_client.get_workout_details.assert_called_once_with("workout1")
        assert result.name == "Nine Hammers"
        assert result.duration_seconds == 3600

    async def test_returns_fractional_graph_trigger_times_as_whole_seconds(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        details = WorkoutDetails.model_validate(
            {
                "id": "dRcyg09t6K",
                "name": "Full Frontal",
                "graphTriggers": [
                    {"time": 1200, "value": 0.4, "type": "FTP"},
                    {"time": 1223.96, "value": 1.05, "type": "MAP"},
                ],
            }
        )
        mock_client.get_workout_details = AsyncMock(return_value=details)

        result = await get_workout_details(mock_context, "dRcyg09t6K")

        assert result.model_dump(mode="json")["graph_triggers"] == [
            {"time": 1200, "value": 0.4, "type": "FTP"},
            {"time": 1224, "value": 1.05, "type": "MAP"},
        ]


# =============================================================================
# Profile Tool Tests
# =============================================================================


class TestGetRiderProfile:
    """Tests for get_rider_profile tool."""

    async def test_returns_profile(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_enhanced_profile: EnhancedRiderProfile,
    ) -> None:
        from wahoo_systm_mcp.client.models import RiderProfile

        mock_client.get_latest_test_profile = AsyncMock(return_value=sample_enhanced_profile)
        mock_client.get_current_profile = AsyncMock(
            return_value=RiderProfile(nm=900, ac=450, map=320, ftp=300, lthr=170)
        )

        result = await get_rider_profile(mock_context)

        assert result.four_dp.nm.watts == 900
        assert result.four_dp.ftp.score == 70
        assert result.rider_type.name == "Attacker"
        assert result.lthr == 170
        assert len(result.heart_rate_zones) == 5
        assert result.heart_rate_zones[0].name == "Recovery"

    async def test_raises_error_when_no_profile(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.get_latest_test_profile = AsyncMock(return_value=None)
        mock_client.get_current_profile = AsyncMock(return_value=None)

        with pytest.raises(ToolError) as exc_info:
            await get_rider_profile(mock_context)

        assert "No rider profile found" in str(exc_info.value)


class TestGetFitnessTestHistory:
    """Tests for get_fitness_test_history tool."""

    async def test_returns_history(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_fitness_test_result: FitnessTestResult,
    ) -> None:
        mock_client.get_fitness_test_history = AsyncMock(
            return_value=([sample_fitness_test_result], 1)
        )

        result = await get_fitness_test_history(mock_context)

        mock_client.get_fitness_test_history.assert_called_once_with(1, 15)
        assert result.total == 1
        assert result.tests[0].name == "Full Frontal"
        four_dp = result.tests[0].four_dp
        assert four_dp is not None
        assert four_dp.nm.watts == 850

    async def test_pagination(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
    ) -> None:
        mock_client.get_fitness_test_history = AsyncMock(return_value=([], 0))

        await get_fitness_test_history(mock_context, page=2, page_size=10)

        mock_client.get_fitness_test_history.assert_called_once_with(2, 10)


class TestGetFitnessTestDetails:
    """Tests for get_fitness_test_details tool."""

    async def test_returns_details(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_fitness_test_details: FitnessTestDetails,
    ) -> None:
        mock_client.get_fitness_test_details = AsyncMock(return_value=sample_fitness_test_details)

        result = await get_fitness_test_details(mock_context, "test1")

        mock_client.get_fitness_test_details.assert_called_once_with("test1")
        assert result.name == "Full Frontal"
        assert result.notes == "Felt strong"
        four_dp = result.four_dp
        assert four_dp is not None
        assert four_dp.nm.watts == 850
        assert len(result.power_curve) == 2
        assert result.activity_data.power == [100, 150, 200]
        analysis = result.analysis
        assert analysis is not None
        assert isinstance(analysis, dict)
        assert analysis["summary"] == "Great test"

    async def test_handles_invalid_analysis_json(
        self,
        mock_context: MagicMock,
        mock_client: MagicMock,
        sample_fitness_test_details: FitnessTestDetails,
    ) -> None:
        sample_fitness_test_details.analysis = "not valid json"
        mock_client.get_fitness_test_details = AsyncMock(return_value=sample_fitness_test_details)

        result = await get_fitness_test_details(mock_context, "test1")

        assert result.analysis is None
