"""
Tests for the "household member removal keeps ledger but revokes access" flow:

- removing a member keeps the expense history and balance (ledger stays
  balanced) but revokes the member's access to the household
- re-inviting the same user creates a new member version, historical expenses
  stay attributed to the old version
- a household admin editing a member does not create a new member version
"""


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _onboard_admin(client):
    response = client.post(
        "/api/onboarding",
        json={"username": "admin", "name": "admin", "password": "adminpwd"},
    )
    assert response.status_code == 200
    return response.get_json()["access_token"]


def _create_user(client, admin_token, username="user", password="userpwd"):
    response = client.post(
        "/api/user/new",
        json={"username": username, "name": username, "password": password},
        headers=_auth(admin_token),
    )
    assert response.status_code == 200
    response = client.post(
        "/api/auth", json={"username": username, "password": password}
    )
    assert response.status_code == 200
    return response.get_json()["access_token"]


def _user_id(client, token):
    response = client.get("/api/user", headers=_auth(token))
    assert response.status_code == 200
    return response.get_json()["id"]


def _create_household(client, admin_token, member_ids):
    response = client.post(
        "/api/household",
        json={"name": "household", "member": member_ids},
        headers=_auth(admin_token),
    )
    assert response.status_code == 200
    return response.get_json()["id"]


def _get_household(client, token, household_id):
    response = client.get(f"/api/household/{household_id}", headers=_auth(token))
    assert response.status_code == 200
    return response.get_json()


def _add_expense(client, token, household_id, paid_by_id, paid_for_ids, amount=100):
    response = client.post(
        f"/api/household/{household_id}/expense",
        json={
            "name": "expense",
            "amount": amount,
            "paid_by": {"id": paid_by_id},
            "paid_for": [{"id": uid} for uid in paid_for_ids],
        },
        headers=_auth(token),
    )
    assert response.status_code == 200
    return response.get_json()


def _member_entries(members, user_id):
    return [m for m in members if m["id"] == user_id]


def test_remove_member_keeps_ledger_but_revokes_access(client):
    admin_token = _onboard_admin(client)
    user_token = _create_user(client, admin_token)
    admin_id = _user_id(client, admin_token)
    user_id = _user_id(client, user_token)
    household_id = _create_household(client, admin_token, [user_id])

    # admin pays 100 for both -> admin +50, user -50
    _add_expense(client, admin_token, household_id, admin_id, [admin_id, user_id])

    members = _get_household(client, admin_token, household_id)["member"]
    assert len(members) == 2
    balances = {m["id"]: m["expense_balance"] for m in members}
    assert balances[admin_id] == 50
    assert balances[user_id] == -50
    assert sum(m["expense_balance"] for m in members) == 0

    # remove the user from the household
    response = client.delete(
        f"/api/household/{household_id}/member/{user_id}",
        headers=_auth(admin_token),
    )
    assert response.status_code == 200

    # access is revoked: the household no longer shows up for the user
    response = client.get("/api/household", headers=_auth(user_token))
    assert response.status_code == 200
    assert len(response.get_json()) == 0

    # access is revoked: only the public household data is visible
    household = _get_household(client, user_token, household_id)
    assert "member" not in household

    # access is revoked: expenses are no longer accessible
    response = client.get(
        f"/api/household/{household_id}/expense", headers=_auth(user_token)
    )
    assert response.status_code == 403

    # the ledger is kept: the removed member is still listed with its balance
    members = _get_household(client, admin_token, household_id)["member"]
    assert len(members) == 2
    removed = _member_entries(members, user_id)
    assert len(removed) == 1
    assert removed[0]["left_at"] is not None
    assert removed[0]["expense_balance"] == -50
    # balances of the remaining members still add up
    assert sum(m["expense_balance"] for m in members) == 0

    # the expense history is kept and still attributed to the removed member
    response = client.get(
        f"/api/household/{household_id}/expense", headers=_auth(admin_token)
    )
    assert response.status_code == 200
    expenses = response.get_json()
    assert len(expenses) == 1
    assert expenses[0]["paid_by_id"] == admin_id
    assert {e["user_id"] for e in expenses[0]["paid_for"]} == {admin_id, user_id}


def test_reinvite_member_creates_new_member_version(client):
    admin_token = _onboard_admin(client)
    user_token = _create_user(client, admin_token)
    admin_id = _user_id(client, admin_token)
    user_id = _user_id(client, user_token)
    household_id = _create_household(client, admin_token, [user_id])

    _add_expense(client, admin_token, household_id, admin_id, [admin_id, user_id])

    # remove and re-invite the same user
    response = client.delete(
        f"/api/household/{household_id}/member/{user_id}",
        headers=_auth(admin_token),
    )
    assert response.status_code == 200
    response = client.put(
        f"/api/household/{household_id}/member/{user_id}",
        json={},
        headers=_auth(admin_token),
    )
    assert response.status_code == 200

    # the user regains access
    response = client.get("/api/household", headers=_auth(user_token))
    assert response.status_code == 200
    assert len(response.get_json()) == 1

    # a new member version was created: the user is listed twice, once as
    # removed (keeping the historical balance) and once active (fresh balance)
    members = _get_household(client, admin_token, household_id)["member"]
    assert len(members) == 3
    entries = _member_entries(members, user_id)
    assert len(entries) == 2
    old = next(m for m in entries if m["left_at"] is not None)
    new = next(m for m in entries if m["left_at"] is None)
    assert old["expense_balance"] == -50
    assert new["expense_balance"] == 0
    assert sum(m["expense_balance"] for m in members) == 0

    # new expenses are attributed to the new member version only
    _add_expense(client, user_token, household_id, user_id, [admin_id, user_id])
    members = _get_household(client, admin_token, household_id)["member"]
    entries = _member_entries(members, user_id)
    old = next(m for m in entries if m["left_at"] is not None)
    new = next(m for m in entries if m["left_at"] is None)
    assert old["expense_balance"] == -50
    assert new["expense_balance"] == 50
    assert _member_entries(members, admin_id)[0]["expense_balance"] == 0
    assert sum(m["expense_balance"] for m in members) == 0


def test_admin_edit_member_does_not_create_new_version(client):
    admin_token = _onboard_admin(client)
    user_token = _create_user(client, admin_token)
    admin_id = _user_id(client, admin_token)
    user_id = _user_id(client, user_token)
    household_id = _create_household(client, admin_token, [user_id])

    _add_expense(client, admin_token, household_id, admin_id, [admin_id, user_id])

    # a normal edit of the member by a household admin
    response = client.put(
        f"/api/household/{household_id}/member/{user_id}",
        json={"admin": False},
        headers=_auth(admin_token),
    )
    assert response.status_code == 200
    assert response.get_json()["admin"] is False

    # the member is updated in place: no new version, balance untouched
    members = _get_household(client, admin_token, household_id)["member"]
    assert len(members) == 2
    entries = _member_entries(members, user_id)
    assert len(entries) == 1
    assert entries[0]["left_at"] is None
    assert entries[0]["admin"] is False
    assert entries[0]["expense_balance"] == -50


def test_remove_owner_transfers_ownership(client):
    admin_token = _onboard_admin(client)
    user_token = _create_user(client, admin_token)
    admin_id = _user_id(client, admin_token)
    user_id = _user_id(client, user_token)
    household_id = _create_household(client, admin_token, [user_id])

    # make the user a household admin, then the owner leaves the household
    response = client.put(
        f"/api/household/{household_id}/member/{user_id}",
        json={"admin": True},
        headers=_auth(admin_token),
    )
    assert response.status_code == 200
    response = client.delete(
        f"/api/household/{household_id}/member/{admin_id}",
        headers=_auth(admin_token),
    )
    assert response.status_code == 200

    # ownership was transferred to the remaining active member
    members = _get_household(client, user_token, household_id)["member"]
    entries = _member_entries(members, user_id)
    assert len(entries) == 1
    assert entries[0]["owner"] is True
    assert entries[0]["left_at"] is None

    # the old owner lost access but stays in the ledger
    response = client.get("/api/household", headers=_auth(admin_token))
    assert response.status_code == 200
    assert len(response.get_json()) == 0
    removed = _member_entries(members, admin_id)
    assert len(removed) == 1
    assert removed[0]["left_at"] is not None
