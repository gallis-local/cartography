import logging
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
import requests

import cartography.intel.fleetdm.policies as policies
import tests.data.fleetdm.policies as test_data


def test_transform_policies():
    result = policies.transform(test_data.MOCK_POLICIES_RESPONSE["policies"])

    assert len(result) == 2
    policy_1 = next(p for p in result if p["id"] == "1")
    assert policy_1["name"] == "Gatekeeper enabled"
    assert policy_1["author_id"] == "1"
    assert policy_1["team_id"] is None


def test_transform_policies_missing_optional_ids():
    raw = [
        {
            "id": 42,
            "name": "no-author-policy",
            "author_id": None,
            "team_id": None,
        }
    ]
    result = policies.transform(raw)

    assert len(result) == 1
    assert result[0]["author_id"] is None
    assert result[0]["team_id"] is None


def test_transform_policies_empty():
    assert policies.transform([]) == []


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status} error", response=response)


def test_sync_skips_load_and_cleanup_on_410(caplog):
    with (
        patch.object(policies, "get", side_effect=_http_error(410)),
        patch.object(policies, "load_policies") as mock_load,
        patch.object(policies, "cleanup") as mock_cleanup,
        caplog.at_level(logging.WARNING),
    ):
        policies.sync(MagicMock(), MagicMock(), "https://fleet", "t", 1, {})

    mock_load.assert_not_called()
    mock_cleanup.assert_not_called()
    assert "HTTP 410" in caplog.text


def test_sync_propagates_other_http_errors():
    with (
        patch.object(policies, "get", side_effect=_http_error(500)),
        patch.object(policies, "load_policies"),
        patch.object(policies, "cleanup"),
    ):
        with pytest.raises(requests.HTTPError):
            policies.sync(MagicMock(), MagicMock(), "https://fleet", "t", 1, {})


def test_sync_uses_v5_unified_url():
    assert policies._POLICIES_URL == "/api/v1/fleet/policies"


def test_transform_policies_v5_fleet_id_key():
    raw = [
        {
            "id": 7,
            "name": "team-policy",
            "fleet_id": 3,
        },
        {
            "id": 8,
            "name": "no-team-policy",
            "fleet_id": None,
        },
    ]
    result = policies.transform(raw)

    by_id = {p["id"]: p for p in result}
    assert by_id["7"]["team_id"] == "3"
    assert by_id["8"]["team_id"] is None


def test_sync_falls_back_to_legacy_on_404():
    with (
        patch.object(policies, "get", side_effect=_http_error(404)),
        patch.object(
            policies,
            "get_legacy",
            return_value=test_data.MOCK_POLICIES_RESPONSE["policies"],
        ),
        patch.object(policies, "load_policies") as mock_load,
        patch.object(policies, "cleanup") as mock_cleanup,
    ):
        policies.sync(MagicMock(), MagicMock(), "https://fleet", "t", 1, {})

    assert mock_load.call_count == 1
    assert mock_cleanup.call_count == 1
    loaded = mock_load.call_args[0][1]
    assert [p["id"] for p in loaded] == ["1", "2"]


def test_sync_skips_when_both_endpoints_gone(caplog):
    with (
        patch.object(policies, "get", side_effect=_http_error(404)),
        patch.object(policies, "get_legacy", side_effect=_http_error(410)),
        patch.object(policies, "load_policies") as mock_load,
        patch.object(policies, "cleanup") as mock_cleanup,
        caplog.at_level(logging.WARNING),
    ):
        policies.sync(MagicMock(), MagicMock(), "https://fleet", "t", 1, {})

    mock_load.assert_not_called()
    mock_cleanup.assert_not_called()
    assert "HTTP 410" in caplog.text


def test_sync_propagates_legacy_errors_after_404():
    with (
        patch.object(policies, "get", side_effect=_http_error(404)),
        patch.object(policies, "get_legacy", side_effect=_http_error(500)),
        patch.object(policies, "load_policies"),
        patch.object(policies, "cleanup"),
    ):
        with pytest.raises(requests.HTTPError):
            policies.sync(MagicMock(), MagicMock(), "https://fleet", "t", 1, {})


def _policies_response(items):
    response = MagicMock()
    response.json.return_value = {"policies": items}
    return response


def test_list_policies_dedupes_when_server_ignores_page_param():
    items = [{"id": i, "name": f"p{i}"} for i in range(policies._PAGE_SIZE)]
    session = MagicMock()
    # A server that ignores `page` returns the same full page every time.
    session.get.return_value = _policies_response(items)

    result = policies._list_policies(session, "https://fleet/api/v1/fleet/policies")

    assert len(result) == policies._PAGE_SIZE
    assert session.get.call_count == 2


def test_list_policies_walks_real_pagination():
    page0 = [{"id": i} for i in range(policies._PAGE_SIZE)]
    page1 = [{"id": policies._PAGE_SIZE}]
    session = MagicMock()
    session.get.side_effect = [
        _policies_response(page0),
        _policies_response(page1),
    ]

    result = policies._list_policies(session, "https://fleet/api/v1/fleet/policies")

    assert [p["id"] for p in result] == list(range(policies._PAGE_SIZE + 1))
    assert session.get.call_count == 2
