"""End-to-end regression for the family attachment multi-reference flow.

The scenario mirrors the reported workflow:

1. One image row/filename is referenced by both the household/shopping entry
   and a private recipe.
2. An authorized owner can open the image inline and as a download through
   either entry context.
3. After a member is removed, that member's still-valid JWT cannot read the
   shopping list, private recipe, image page, or download URL.
4. The owner remains authorized when switching entries.
5. A public/link recipe share works while valid; changing it back to private
   invalidates the share and the direct image request is denied.
"""

from types import SimpleNamespace

import pytest

from app import app
from app.models import File, Household
from app.models.recipe import RecipeVisibility
import app.controller.upload.upload_controller as upload_controller

# 1x1 transparent PNG.
PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d49444154789c6360000002000100ffff03000006000557bfabd400"
    "00000049454e44ae426082"
)


@pytest.fixture
def attachment_flow(client, tmp_path, monkeypatch):
    upload_dir = tmp_path / "upload"
    upload_dir.mkdir()
    monkeypatch.setattr(upload_controller, "UPLOAD_FOLDER", str(upload_dir))

    owner_login = client.post(
        "/api/onboarding",
        json={
            "username": "owner",
            "name": "Family Owner",
            "password": "owner-password",
        },
    )
    assert owner_login.status_code == 200, owner_login.get_json()
    owner_token = owner_login.get_json()["access_token"]
    client.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {owner_token}"
    owner_id = client.get("/api/user").get_json()["id"]

    create_member = client.post(
        "/api/user/new",
        json={
            "username": "member",
            "name": "Family Member",
            "password": "member-password",
        },
    )
    assert create_member.status_code == 200, create_member.get_json()

    member_client = app.test_client()
    member_login = member_client.post(
        "/api/auth",
        json={"username": "member", "password": "member-password"},
    )
    assert member_login.status_code == 200, member_login.get_json()
    member_token = member_login.get_json()["access_token"]
    member_id = member_login.get_json()["user"]["id"]
    member_client.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {member_token}"

    household_response = client.post(
        "/api/household",
        json={
            "name": "Family Attachment Household",
            "member": [owner_id, member_id],
        },
    )
    assert household_response.status_code == 200, household_response.get_json()
    household_id = household_response.get_json()["id"]

    shoppinglists = client.get(f"/api/household/{household_id}/shoppinglist")
    assert shoppinglists.status_code == 200, shoppinglists.get_json()
    shoppinglist_id = shoppinglists.get_json()[0]["id"]

    filename = "family-quote-multi-reference.png"
    (upload_dir / filename).write_bytes(PNG_BYTES)
    # Deliberately keep the removed member as the upload creator.  Ownership
    # must not become a permanent bypass for a household attachment.
    File(filename=filename, blur_hash=None, created_by=member_id).save()

    recipe_response = client.post(
        f"/api/household/{household_id}/recipe",
        json={
            "name": "Quote Recipe",
            "description": "Recipe entry references the quote image.",
            "photo": filename,
            "visibility": RecipeVisibility.PRIVATE.value,
            "items": [],
        },
    )
    assert recipe_response.status_code == 200, recipe_response.get_json()
    recipe_id = recipe_response.get_json()["id"]

    # The same File row is also the household/shopping-entry image reference.
    household = Household.find_by_id(household_id)
    assert household is not None
    household.photo = filename
    household.save()

    return SimpleNamespace(
        client=client,
        member_client=member_client,
        anonymous_client=app.test_client(),
        owner_id=owner_id,
        member_id=member_id,
        household_id=household_id,
        shoppinglist_id=shoppinglist_id,
        recipe_id=recipe_id,
        filename=filename,
        upload_dir=upload_dir,
    )


def test_authorized_members_have_consistent_access_across_entries(
    attachment_flow,
):
    flow = attachment_flow

    shopping_response = flow.member_client.get(
        f"/api/household/{flow.household_id}/shoppinglist"
    )
    assert shopping_response.status_code == 200
    assert shopping_response.get_json()[0]["id"] == flow.shoppinglist_id

    household_entry = flow.member_client.get(f"/api/household/{flow.household_id}")
    assert household_entry.status_code == 200
    assert household_entry.get_json()["photo"] == flow.filename

    recipe_entry = flow.member_client.get(f"/api/recipe/{flow.recipe_id}")
    assert recipe_entry.status_code == 200
    assert recipe_entry.get_json()["photo"] == flow.filename

    for client in (flow.client, flow.member_client):
        image_response = client.get(f"/api/upload/{flow.filename}")
        assert image_response.status_code == 200
        assert image_response.data == PNG_BYTES
        assert "no-store" in image_response.headers["Cache-Control"]
        assert image_response.headers["X-Content-Type-Options"] == "nosniff"

        download_response = client.get(f"/api/upload/{flow.filename}?download=1")
        assert download_response.status_code == 200
        assert download_response.data == PNG_BYTES
        disposition = download_response.headers["Content-Disposition"]
        assert "attachment" in disposition
        assert flow.filename in disposition

        explicit_download = client.get(f"/api/upload/{flow.filename}/download")
        assert explicit_download.status_code == 200
        assert "attachment" in explicit_download.headers["Content-Disposition"]


def test_removed_member_is_denied_from_every_entry_and_download(
    attachment_flow,
):
    flow = attachment_flow

    removal = flow.client.delete(
        f"/api/household/{flow.household_id}/member/{flow.member_id}"
    )
    assert removal.status_code == 200, removal.get_json()

    # The old access token is still syntactically valid and not revoked, but
    # the membership version is gone.
    assert (
        flow.member_client.get(
            f"/api/household/{flow.household_id}/shoppinglist"
        ).status_code
        == 403
    )
    assert flow.member_client.get(f"/api/recipe/{flow.recipe_id}").status_code == 403
    assert flow.member_client.get(f"/api/upload/{flow.filename}").status_code == 403
    assert (
        flow.member_client.get(f"/api/upload/{flow.filename}?download=1").status_code
        == 403
    )
    assert (
        flow.member_client.get(f"/api/upload/{flow.filename}/download").status_code
        == 403
    )

    # An authorized owner can still switch between the same entries.
    assert (
        flow.client.get(f"/api/household/{flow.household_id}/shoppinglist").status_code
        == 200
    )
    assert flow.client.get(f"/api/recipe/{flow.recipe_id}").status_code == 200
    assert flow.client.get(f"/api/upload/{flow.filename}").status_code == 200


def test_revoked_public_share_does_not_keep_image_downloadable(
    attachment_flow,
):
    flow = attachment_flow

    make_link_public = flow.client.post(
        f"/api/recipe/{flow.recipe_id}",
        json={"visibility": RecipeVisibility.LINK.value},
    )
    assert make_link_public.status_code == 200, make_link_public.get_json()

    public_recipe = flow.anonymous_client.get(f"/api/recipe/{flow.recipe_id}")
    assert public_recipe.status_code == 200
    assert public_recipe.get_json()["photo"] == flow.filename

    public_image = flow.anonymous_client.get(f"/api/upload/{flow.filename}")
    assert public_image.status_code == 200
    assert public_image.data == PNG_BYTES
    assert "no-store" in public_image.headers["Cache-Control"]

    # Invalidating the share returns the recipe to private household access.
    revoke_share = flow.client.post(
        f"/api/recipe/{flow.recipe_id}",
        json={"visibility": RecipeVisibility.PRIVATE.value},
    )
    assert revoke_share.status_code == 200, revoke_share.get_json()

    # The optional-JWT route still reports missing authentication as 401; an
    # authenticated but removed member is covered above and receives 403.
    assert flow.anonymous_client.get(f"/api/recipe/{flow.recipe_id}").status_code == 401
    assert flow.anonymous_client.get(f"/api/upload/{flow.filename}").status_code == 401
    assert (
        flow.anonymous_client.get(f"/api/upload/{flow.filename}?download=1").status_code
        == 401
    )
