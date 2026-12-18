import logging
from typing import Any

import neo4j
import requests

from cartography.client.core.tx import load
from cartography.graph.job import GraphJob
from cartography.models.fleetdm.policy import FleetDMPolicySchema
from cartography.util import timeit

logger = logging.getLogger(__name__)

# Fleet v5 unified policy listing: GET /api/v1/fleet/policies returns every
# policy across all scopes ("All fleets" scope = no fleet_id query parameter),
# and each policy object names its team in the "fleet_id" wire key. Source of
# truth: server/fleet/api_policies.go (ListPoliciesRequest/Response) and
# server/service/client_policies.go (Client.GetPolicies) in fleetdm/fleet.
_POLICIES_URL = "/api/v1/fleet/policies"

# Pre-v5 endpoint. Fleet v5 answers 410 Gone for it (as it does for the
# per-team /teams/{id}/policies endpoints); kept as a fallback so the module
# still works against Fleet 4.x deployments.
_LEGACY_POLICIES_URL = "/api/v1/fleet/global/policies"

_TIMEOUT = (60, 60)
_PAGE_SIZE = 100


@timeit
def sync(
    neo4j_session: neo4j.Session,
    api_session: requests.Session,
    base_url: str,
    tenant_id: str,
    update_tag: int,
    common_job_parameters: dict[str, Any],
) -> None:
    logger.info("Starting FleetDM policies sync")
    policies = _fetch_policies(api_session, base_url)
    if policies is None:
        # Every candidate endpoint was removed on this Fleet version. Skip the
        # whole step (no load, no cleanup) so previously-synced policy nodes
        # are not wiped as if Fleet reported "no policies".
        return
    transformed = transform(policies)
    load_policies(neo4j_session, transformed, tenant_id, update_tag)
    cleanup(neo4j_session, common_job_parameters)
    logger.info("Completed FleetDM policies sync")


def _fetch_policies(
    api_session: requests.Session,
    base_url: str,
) -> list[dict[str, Any]] | None:
    """Fetch all policies, preferring the Fleet v5 unified endpoint.

    Returns the policies list, or None when every candidate endpoint answered
    410 Gone (removed in Fleet v5+), which the caller must treat as "skip this
    step" rather than "there are no policies". Any other HTTP error propagates.
    """
    try:
        return get(api_session, base_url)
    except requests.HTTPError as e:
        status = getattr(e.response, "status_code", None)
        if status == 410:
            _log_gone(_POLICIES_URL)
            return None
        if status != 404:
            raise
        # Unified endpoint absent (pre-v5 Fleet without it): fall back to the
        # legacy global endpoint.
    try:
        return get_legacy(api_session, base_url)
    except requests.HTTPError as e:
        if getattr(e.response, "status_code", None) != 410:
            raise
        _log_gone(_LEGACY_POLICIES_URL, also=_POLICIES_URL)
        return None


def _log_gone(url: str, also: str | None = None) -> None:
    removed = f"{url} and {also}" if also else url
    logger.warning(
        "Fleet removed %s (HTTP 410 Gone, Fleet v5+); skipping FleetDM "
        "policies sync. Policy data will be STALE/ABSENT in the graph until "
        "the sync targets an endpoint this Fleet serves.",
        removed,
    )


@timeit
def get(
    api_session: requests.Session,
    base_url: str,
) -> list[dict[str, Any]]:
    """List all policies via the Fleet v5 unified endpoint ("All fleets")."""
    return _list_policies(api_session, f"{base_url}{_POLICIES_URL}")


@timeit
def get_legacy(
    api_session: requests.Session,
    base_url: str,
) -> list[dict[str, Any]]:
    """List policies via the pre-v5 global endpoint (removed on Fleet v5+)."""
    return _list_policies(api_session, f"{base_url}{_LEGACY_POLICIES_URL}")


def _list_policies(
    api_session: requests.Session,
    url: str,
) -> list[dict[str, Any]]:
    """Page through a Fleet policies endpoint.

    The v5 ListPoliciesResponse carries no pagination meta (unlike most
    paginated Fleet endpoints), so this pages defensively: it stops when a page
    is short OR when a page contributes no new policy ids, which terminates
    even against a server that ignores the page parameter and repeats the full
    list.
    """
    policies: list[dict[str, Any]] = []
    seen: set[Any] = set()
    page = 0
    while True:
        response = api_session.get(
            url,
            params={"page": page, "per_page": _PAGE_SIZE},
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        # Fleet marshals an empty policy list as {"policies": null} (explicit
        # nil in ListPoliciesResponse.MarshalJSON), so use `or []`, not
        # `get(..., [])` which would return None for an existing null key.
        items = (
            (payload.get("policies") or []) if isinstance(payload, dict) else payload
        )
        fresh = [p for p in items if p.get("id") not in seen]
        seen.update(p.get("id") for p in items)
        policies.extend(fresh)
        if len(items) < _PAGE_SIZE or not fresh:
            break
        page += 1
    return policies


def transform(api_result: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for policy in api_result:
        # Fleet v5 names the team key "fleet_id"; pre-v5 used "team_id".
        team = policy["fleet_id"] if "fleet_id" in policy else policy.get("team_id")
        result.append(
            {
                "id": str(policy.get("id")),
                "name": policy.get("name"),
                "query": policy.get("query"),
                "description": policy.get("description"),
                "resolution": policy.get("resolution"),
                "platform": policy.get("platform"),
                "critical": policy.get("critical"),
                "author_id": (
                    str(policy["author_id"]) if policy.get("author_id") else None
                ),
                "author_name": policy.get("author_name"),
                "author_email": policy.get("author_email"),
                "team_id": str(team) if team else None,
                "passing_host_count": policy.get("passing_host_count"),
                "failing_host_count": policy.get("failing_host_count"),
                "created_at": policy.get("created_at"),
                "updated_at": policy.get("updated_at"),
            }
        )
    return result


@timeit
def load_policies(
    neo4j_session: neo4j.Session,
    data: list[dict[str, Any]],
    tenant_id: str,
    update_tag: int,
) -> None:
    load(
        neo4j_session,
        FleetDMPolicySchema(),
        data,
        lastupdated=update_tag,
        TENANT_ID=tenant_id,
    )


@timeit
def cleanup(
    neo4j_session: neo4j.Session,
    common_job_parameters: dict[str, Any],
) -> None:
    GraphJob.from_node_schema(
        FleetDMPolicySchema(),
        common_job_parameters,
    ).run(neo4j_session)
