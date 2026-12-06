import gevent
from app.config import SUPPORTED_LANGUAGES
from app.helpers import validate_args, authorize_household, RequiredRights
from flask import jsonify, Blueprint
from app.errors import NotFoundRequest
from flask_jwt_extended import current_user, jwt_required
from app.models import Household, HouseholdMember, LedgerAudit, Shoppinglist, User
from app.service.import_language import importLanguage
from app.service.file_has_access_or_download import file_has_access_or_download
from app.service.household_membership import (
    remove_household_member,
    upsert_household_member,
)
from app.util.family_expense_ledger import DEFAULT_FAMILY_TIMEZONE, normalize_timezone
from .schemas import AddHousehold, UpdateHousehold, UpdateHouseholdMember
from app import socketio, db

household = Blueprint("household", __name__)


@household.route("", methods=["GET"])
@jwt_required()
def getUserHouseholds():
    return jsonify(
        [
            e.household.obj_to_dict()
            for e in HouseholdMember.find_by_user(current_user.id)
        ]
    )


@household.route("/<int:household_id>", methods=["GET"])
@jwt_required()
def getHousehold(household_id):
    household = Household.find_by_id(household_id)
    if not household:
        raise NotFoundRequest()

    if current_user:
        member = HouseholdMember.find_by_ids(household_id, current_user.id)
        if current_user.admin or member:
            return jsonify(household.obj_to_dict())

    return jsonify(household.obj_to_public_dict())


@household.route("", methods=["POST"])
@jwt_required()
@validate_args(AddHousehold)
def addHousehold(args):
    household = Household()
    household.name = args["name"]
    if "photo" in args and args["photo"] != household.photo:
        household.photo = file_has_access_or_download(args["photo"], household.photo)
    if "language" in args and args["language"] in SUPPORTED_LANGUAGES:
        household.language = args["language"]
    if "currency" in args:
        household.currency = args["currency"]
    if "timezone" in args:
        household.timezone = normalize_timezone(args["timezone"])
    if "planner_feature" in args:
        household.planner_feature = args["planner_feature"]
    if "expenses_feature" in args:
        household.expenses_feature = args["expenses_feature"]
    if "view_ordering" in args:
        household.view_ordering = args["view_ordering"]
    if "link" in args:
        household.link = args["link"]
    if "description" in args:
        household.link = args["description"]

    household.save()

    member = HouseholdMember()
    member.household_id = household.id
    member.user_id = current_user.id
    member.owner = True
    member.save()

    if "member" in args:
        for uid in args["member"]:
            if uid == current_user.id:
                continue
            if not User.find_by_id(uid):
                continue
            member = HouseholdMember()
            member.household_id = household.id
            member.user_id = uid
            member.save()

    Shoppinglist(name="Default", household_id=household.id).save()

    if household.language:
        gevent.spawn(importLanguage, household.id, household.language, True)

    return jsonify(household.obj_to_dict())


@household.route("/<int:household_id>", methods=["POST"])
@jwt_required()
@authorize_household(required=RequiredRights.ADMIN)
@validate_args(UpdateHousehold)
def updateHousehold(args, household_id):
    household = Household.find_by_id(household_id)
    if not household:
        raise NotFoundRequest()

    if "name" in args:
        household.name = args["name"]
    if "photo" in args and args["photo"] != household.photo:
        household.photo = file_has_access_or_download(args["photo"], household.photo)
    if (
        "language" in args
        and not household.language
        and args["language"] in SUPPORTED_LANGUAGES
    ):
        household.language = args["language"]
        gevent.spawn(importLanguage, household.id, household.language)
    if "currency" in args:
        household.currency = args["currency"]
    timezone_changed = False
    previous_timezone = household.timezone or DEFAULT_FAMILY_TIMEZONE
    previous_ledger_version = household.ledger_version or 1
    if "timezone" in args:
        next_timezone = normalize_timezone(args["timezone"])
        timezone_changed = next_timezone != previous_timezone
        household.timezone = next_timezone
        if timezone_changed:
            # Month buckets and cached report snapshots depend on the timezone.
            household.ledger_version = previous_ledger_version + 1
    if "planner_feature" in args:
        household.planner_feature = args["planner_feature"]
    if "expenses_feature" in args:
        household.expenses_feature = args["expenses_feature"]
    if "view_ordering" in args:
        household.view_ordering = args["view_ordering"]
    if "link" in args:
        household.link = args["link"].strip()[:255]
    if "description" in args:
        household.description = args["description"].strip()[:255]

    household.save()
    if timezone_changed:
        LedgerAudit.record(
            household_id=household_id,
            audit_type="family_timezone_changed",
            summary=(
                f"Family timezone changed from {previous_timezone} to "
                f"{household.timezone}; ledger version {previous_ledger_version} -> "
                f"{household.ledger_version}"
            ),
            actor_user_id=current_user.id,
            ledger_version_from=previous_ledger_version,
            ledger_version_to=household.ledger_version,
            payload={
                "previous_timezone": previous_timezone,
                "next_timezone": household.timezone,
                "report_bucketing": "family_timezone",
            },
        )
    return jsonify(household.obj_to_dict())


@household.route("/<int:household_id>", methods=["DELETE"])
@jwt_required()
@authorize_household(required=RequiredRights.ADMIN)
def deleteHouseholdById(household_id: int):
    hms = HouseholdMember.find_by_household(household_id)
    for hm in hms:
        db.session.delete(hm)
    db.session.commit()
    socketio.close_room("household/" + str(household_id))
    return jsonify({"msg": "DONE"})


@household.route("/<int:household_id>/member/<int:user_id>", methods=["PUT"])
@jwt_required()
@authorize_household(required=RequiredRights.ADMIN)
@validate_args(UpdateHouseholdMember)
def putHouseholdMember(args, household_id: int, user_id: int):
    admin = args["admin"] if "admin" in args else None
    hm = upsert_household_member(
        household_id,
        user_id,
        admin=admin,
        actor_user_id=current_user.id,
    )
    return jsonify(hm.obj_to_user_dict())


@household.route("/<int:household_id>/member/<int:user_id>", methods=["DELETE"])
@jwt_required()
@authorize_household(required=RequiredRights.ADMIN_OR_SELF)
def deleteHouseholdMember(household_id: int, user_id: int):
    hm, audit = remove_household_member(
        household_id, user_id, actor_user_id=current_user.id
    )
    return jsonify(
        {
            "msg": "DONE",
            "user_id": user_id,
            "removed_at": hm.removed_at.isoformat() if hm.removed_at else None,
            "audit_id": audit.id if audit else None,
        }
    )
