"""The running API and docs/api-contracts/openapi.yaml must describe the same thing.

conftest.ContractClient already checks every response body. These tests check
the shape of the API itself: routes, methods, and which roles may call them.
"""
import contractlib
from app.core.config import API_PREFIX

SPEC = contractlib.load()
# Built in later stages; listed here so that a route missing by accident is still caught.
LATER = set()


def operations(paths, prefix=""):
    return {(m, p[len(prefix):]) for p, item in paths.items() if p.startswith(prefix)
            for m in item if m in contractlib.METHODS}


def test_every_implemented_route_is_in_the_contract_and_nothing_is_missing(app):
    built = operations(app.openapi()["paths"], API_PREFIX)
    contract = operations(SPEC["paths"])
    assert built - contract == set(), "the API has routes the contract does not describe"
    missing = {(m, p) for m, p in contract - built if p not in LATER}
    assert missing == set(), "the contract promises routes that are not built and not listed as later"
    assert {p for _, p in built} & LATER == set(), "a route was built: remove it from LATER"


def test_roles_in_the_contract_are_the_roles_the_api_enforces(api, seeded):
    """Call each built route as each role with an empty body: 403 exactly when the contract excludes the role."""
    tokens = {"doctor": api.login(seeded["doctor_a"])["access_token"],
              "admin": api.login(seeded["admin_a"])["access_token"]}
    reg = api.post("/auth/register", token=None, expect=201, json={
        "email": "p@example.com", "password": "a-long-enough-password", "full_name": "P"})
    tokens["patient"] = reg.json()["access_token"]
    uid = "00000000-0000-4000-8000-000000000000"
    checked = 0
    for route, item in SPEC["paths"].items():
        if route in LATER:
            continue
        for method in contractlib.METHODS:
            op = item.get(method)
            if not op or op.get("security") == []:
                continue
            allowed = op.get("x-roles", ["patient", "doctor", "admin"])
            path = API_PREFIX + route.replace("{patient_id}", uid).replace("{scan_id}", uid).replace("{analysis_id}", uid).replace("{report_id}", uid)
            for role, token in tokens.items():
                r = api.client.request(method, path, headers={"Authorization": f"Bearer {token}"}, json={})
                assert (r.status_code == 403) == (role not in allowed), \
                    f"{method.upper()} {route} as {role}: got {r.status_code}, contract allows {allowed}"
                checked += 1
            # and nobody gets in without a token
            assert api.client.request(method, path, json={}).status_code == 401, f"{method.upper()} {route} is open"
    assert checked >= 78
