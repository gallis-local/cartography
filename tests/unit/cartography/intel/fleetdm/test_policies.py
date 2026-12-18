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
