"""Sign up, sign in, tokens and roles."""
import time

import jwt

from conftest import PASSWORD

NEW = {"email": "Omar.Fathy@Example.com", "password": "a-long-enough-password", "full_name": "Omar Fathy"}


def test_health_needs_no_token(api):
    body = api.get("/health", token=None, expect=200).json()
    assert body["status"] == "ok" and body["api_version"] == "0.1.3"


def test_register_creates_an_unlinked_patient(api):
    body = api.post("/auth/register", json=NEW, token=None, expect=201).json()
    user = body["user"]
    assert user["role"] == "patient" and user["organisation_id"] is None and user["patient_id"] is None
    assert user["email"] == "omar.fathy@example.com"            # stored in lower case
    assert body["token_type"] == "bearer" and body["expires_in"] == 900


def test_register_cannot_choose_a_role(api):
    r = api.post("/auth/register", json={**NEW, "role": "admin"}, token=None, expect=422)
    assert r.json()["error"]["code"] == "validation_error"


def test_register_same_email_twice_is_refused_whatever_the_case(api):
    api.post("/auth/register", json=NEW, token=None, expect=201)
    r = api.post("/auth/register", json={**NEW, "email": "OMAR.FATHY@example.com"}, token=None, expect=409)
    assert r.json()["error"]["code"] == "email_taken"


def test_short_password_is_refused_with_the_field_named(api):
    r = api.post("/auth/register", json={**NEW, "password": "short"}, token=None, expect=422)
    assert [d["field"] for d in r.json()["error"]["details"]] == ["password"]


def test_login_wrong_password_and_unknown_email_look_the_same(api, seeded):
    a = api.post("/auth/login", json={"email": seeded["doctor_a"], "password": "wrong-password"}, token=None, expect=401)
    b = api.post("/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"}, token=None, expect=401)
    assert a.json()["error"] == b.json()["error"] == {"code": "invalid_credentials", "message": "Email or password is wrong."}


def test_login_is_blocked_after_five_failures_even_with_the_right_password(api, seeded):
    bad = {"email": seeded["doctor_a"], "password": "wrong-password"}
    for _ in range(5):
        api.post("/auth/login", json=bad, token=None, expect=401)
    r = api.post("/auth/login", json={"email": seeded["doctor_a"], "password": PASSWORD}, token=None, expect=429)
    assert r.json()["error"]["code"] == "rate_limited" and int(r.headers["Retry-After"]) > 0
    # another account is not affected
    api.post("/auth/login", json={"email": seeded["admin_a"], "password": PASSWORD}, token=None, expect=200)


def test_calls_without_or_with_a_bad_token_are_refused(api, seeded):
    assert api.get("/me", token=None, expect=401).json()["error"]["code"] == "unauthorized"
    assert api.get("/me", token="not-a-token", expect=401).json()["error"]["code"] == "unauthorized"


def test_token_signed_with_another_secret_is_refused(api, seeded, db):
    from app.models import User
    user = db.query(User).filter_by(email=seeded["admin_a"]).one()
    forged = jwt.encode({"sub": user.id, "role": "admin", "typ": "access", "exp": int(time.time()) + 600},
                        "another-secret-another-secret-another-0123", algorithm="HS256")
    assert api.get("/me", token=forged, expect=401).json()["error"]["code"] == "unauthorized"


def test_expired_token_says_token_expired(api, app, seeded, db):
    from app.models import User
    user = db.query(User).filter_by(email=seeded["doctor_a"]).one()
    old = jwt.encode({"sub": user.id, "role": "doctor", "typ": "access", "exp": int(time.time()) - 5},
                     app.state.settings.jwt_secret, algorithm="HS256")
    assert api.get("/me", token=old, expect=401).json()["error"]["code"] == "token_expired"


def test_refresh_gives_a_new_pair_and_the_old_refresh_token_dies(api, seeded):
    first = api.login(seeded["doctor_a"])
    second = api.post("/auth/refresh", json={"refresh_token": first["refresh_token"]}, token=None, expect=200).json()
    assert second["refresh_token"] != first["refresh_token"]
    api.get("/me", token=second["access_token"], expect=200)
    api.post("/auth/refresh", json={"refresh_token": first["refresh_token"]}, token=None, expect=401)


def test_reusing_a_refresh_token_cancels_the_newer_one_too(api, seeded):
    first = api.login(seeded["doctor_a"])
    second = api.post("/auth/refresh", json={"refresh_token": first["refresh_token"]}, token=None, expect=200).json()
    api.post("/auth/refresh", json={"refresh_token": first["refresh_token"]}, token=None, expect=401)   # reuse
    api.post("/auth/refresh", json={"refresh_token": second["refresh_token"]}, token=None, expect=401)


def test_logout_cancels_the_refresh_token(api, seeded):
    pair = api.login(seeded["doctor_a"])
    api.post("/auth/logout", json={"refresh_token": pair["refresh_token"]}, expect=204)
    api.post("/auth/refresh", json={"refresh_token": pair["refresh_token"]}, token=None, expect=401)


def test_me_and_update_me(doctor, seeded):
    assert doctor.get("/me", expect=200).json()["email"] == seeded["doctor_a"]
    body = doctor.patch("/me", json={"full_name": "Dr. Salma Hassan", "phone": "+20 100 000 0001"}, expect=200).json()
    assert body["full_name"] == "Dr. Salma Hassan" and body["phone"] == "+20 100 000 0001"
    doctor.patch("/me", json={"role": "admin"}, expect=422)      # a user cannot change their own role


def test_organisation_is_the_callers_own(doctor, api, seeded):
    assert doctor.get("/organisation", expect=200).json() == {"id": seeded["org_a"], "name": "Clinic A", "type": "clinic"}
    assert api.as_user(seeded["doctor_b"]).get("/organisation", expect=200).json()["type"] == "hospital"


def test_only_an_admin_manages_staff(doctor, admin, api, seeded):
    new = {"email": "new.doctor@example.com", "full_name": "New Doctor", "role": "doctor", "temporary_password": PASSWORD}
    doctor.post("/users", json=new, expect=403)
    doctor.get("/users", expect=403)
    created = admin.post("/users", json=new, expect=201).json()
    assert created["role"] == "doctor" and created["organisation_id"] == seeded["org_a"]
    admin.post("/users", json=new, expect=409)
    listed = admin.get("/users", expect=200).json()
    assert listed["total"] == 3 and {u["organisation_id"] for u in listed["items"]} == {seeded["org_a"]}
    assert created["must_change_password"] is True
    # the new account can sign in, but can do nothing until its owner replaces the admin's password
    new_doctor = api.as_user("new.doctor@example.com")
    assert new_doctor.get("/patients", expect=403).json()["error"]["code"] == "password_change_required"
    assert new_doctor.get("/me", expect=200).json()["must_change_password"] is True
    pair = new_doctor.post("/me/password", expect=200,
                           json={"current_password": PASSWORD, "new_password": "the-doctors-own-password"}).json()
    assert pair["user"]["must_change_password"] is False
    new_doctor.token = pair["access_token"]
    new_doctor.get("/patients", expect=200)
    # the password the admin knew no longer signs in
    api.post("/auth/login", json={"email": "new.doctor@example.com", "password": PASSWORD}, token=None, expect=401)


def test_admin_cannot_create_a_patient_account_through_users(admin):
    admin.post("/users", json={"email": "p@example.com", "full_name": "P", "role": "patient",
                               "temporary_password": PASSWORD}, expect=422)


def test_a_patient_account_cannot_reach_staff_routes(api):
    token = api.post("/auth/register", json=NEW, token=None, expect=201).json()["access_token"]
    for path in ("/patients", "/organisation", "/users", "/audit-logs"):
        assert api.get(path, token=token, expect=403).json()["error"]["code"] == "forbidden"
