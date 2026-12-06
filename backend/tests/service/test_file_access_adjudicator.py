from app.service.file_access_adjudicator import (
    FileReference,
    FileReferenceKind,
    RecipeShareVisibility,
    adjudicate_file_access,
)


def test_active_member_is_allowed_for_either_family_entry():
    references = [
        FileReference(FileReferenceKind.HOUSEHOLD, household_id=7, entry_id=1),
        FileReference(
            FileReferenceKind.RECIPE,
            household_id=7,
            entry_id=9,
            visibility=RecipeShareVisibility.PRIVATE,
        ),
    ]
    verdict = adjudicate_file_access(
        authenticated=True,
        references=references,
        member_household_ids={7},
    )
    assert verdict.allowed


def test_removed_member_creator_cannot_use_upload_ownership_bypass():
    references = [
        FileReference(FileReferenceKind.HOUSEHOLD, household_id=7),
        FileReference(
            FileReferenceKind.RECIPE,
            household_id=7,
            visibility=RecipeShareVisibility.PRIVATE,
        ),
    ]
    verdict = adjudicate_file_access(
        authenticated=True,
        is_creator=True,
        references=references,
        member_household_ids=set(),
    )
    assert not verdict.allowed


def test_public_recipe_share_is_allowed_but_revoked_share_is_not():
    public_ref = [
        FileReference(
            FileReferenceKind.RECIPE,
            household_id=7,
            visibility=RecipeShareVisibility.PUBLIC,
        )
    ]
    assert adjudicate_file_access(authenticated=False, references=public_ref).allowed

    private_ref = [
        FileReference(
            FileReferenceKind.RECIPE,
            household_id=7,
            visibility=RecipeShareVisibility.PRIVATE,
        )
    ]
    assert not adjudicate_file_access(
        authenticated=False, references=private_ref
    ).allowed


def test_unreferenced_upload_remains_available_to_creator():
    assert adjudicate_file_access(
        authenticated=True, is_creator=True, references=[]
    ).allowed
    assert not adjudicate_file_access(
        authenticated=True, is_creator=False, references=[]
    ).allowed
