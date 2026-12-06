from datetime import datetime, timezone
from sqlalchemy.sql.expression import desc
from sqlalchemy import or_
from sqlalchemy.orm import selectinload
from app.errors import NotFoundRequest
from flask import jsonify, Blueprint
from flask_jwt_extended import current_user, jwt_required
from app import db
from app.helpers import validate_args, authorize_household, RequiredRights
from app.models import (
    Expense,
    ExpensePaidFor,
    ExpenseCategory,
    Household,
    HouseholdMember,
    LedgerAudit,
)
from app.service.recalculate_balances import recalculateBalances
from app.service.file_has_access_or_download import file_has_access_or_download
from app.util.family_expense_ledger import (
    family_period_bounds,
    family_month_bounds,
    family_month_key,
    summarize_overview_entries,
)
from .schemas import (
    GetExpenses,
    AddExpense,
    UpdateExpense,
    AddExpenseCategory,
    UpdateExpenseCategory,
    GetExpenseOverview,
)

expense = Blueprint("expense", __name__)
expenseHousehold = Blueprint("expense", __name__)


@expenseHousehold.route("", methods=["GET"])
@jwt_required()
@authorize_household()
@validate_args(GetExpenses)
def getAllExpenses(args, household_id):
    filter = [Expense.household_id == household_id]
    if "month" in args and args["month"]:
        household = Household.find_by_id(household_id)
        family_timezone = household.timezone if household else None
        month_start_utc, month_end_utc = family_month_bounds(
            args["month"], family_timezone
        )
        # Expense.date is stored as UTC wall time in a timezone-naive DateTime.
        month_start = month_start_utc.replace(tzinfo=None)
        month_end = month_end_utc.replace(tzinfo=None)
        filter.extend(
            [
                Expense.date >= month_start,
                Expense.date < month_end,
            ]
        )
    if "startAfterId" in args:
        filter.append(Expense.id < args["startAfterId"])
    if "startAfterDate" in args and "month" not in args:
        filter.append(
            Expense.date
            < datetime.fromtimestamp(args["startAfterDate"] / 1000, timezone.utc)
        )
    if "endBeforeDate" in args and "month" not in args:
        filter.append(
            Expense.date
            > datetime.fromtimestamp(args["endBeforeDate"] / 1000, timezone.utc)
        )

    if "view" in args and args["view"] == 1:
        subquery = (
            db.session.query(ExpensePaidFor.expense_id)
            .filter(ExpensePaidFor.user_id == current_user.id)
            .scalar_subquery()
        )
        filter.append(Expense.id.in_(subquery))

    if "filter" in args:
        if None in args["filter"]:
            filter.append(
                or_(
                    Expense.category_id == None, Expense.category_id.in_(args["filter"])
                )
            )
        else:
            filter.append(Expense.category_id.in_(args["filter"]))

    if "search" in args and args["search"]:
        if "*" in args["search"] or "_" in args["search"]:
            query = (
                args["search"].replace("_", "__").replace("*", "%").replace("?", "_")
            )
        else:
            query = "%{0}%".format(args["search"])
        filter.append(Expense.name.ilike(query))

    return jsonify(
        [
            e.obj_to_full_dict()
            for e in Expense.query.order_by(desc(Expense.date))
            .filter(*filter)
            .join(Expense.category, isouter=True)
            .limit(30)
            .all()
        ]
    )


@expense.route("/<int:id>", methods=["GET"])
@jwt_required()
def getExpenseById(id):
    expense = Expense.find_by_id(id)
    if not expense:
        raise NotFoundRequest()
    expense.checkAuthorized()
    return jsonify(expense.obj_to_full_dict())


@expenseHousehold.route("", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(AddExpense)
def addExpense(args, household_id):
    member = HouseholdMember.find_by_ids(household_id, args["paid_by"]["id"])
    if not member:
        raise NotFoundRequest()
    household = Household.find_by_id(household_id)
    family_timezone = household.timezone if household else None
    expense = Expense()
    expense.name = args["name"]
    expense.amount = args["amount"]
    expense.household_id = household_id
    if "description" in args:
        expense.description = args["description"]
    if "date" in args:
        expense.date = datetime.fromtimestamp(args["date"] / 1000, timezone.utc)
    else:
        expense.date = datetime.now(timezone.utc)
    expense.family_month = family_month_key(expense.date, family_timezone)
    expense.ledger_version = household.ledger_version if household else 1
    if "photo" in args and args["photo"] != expense.photo:
        expense.photo = file_has_access_or_download(args["photo"], expense.photo)
    if "category" in args:
        if args["category"] is not None:
            category = ExpenseCategory.find_by_id(args["category"])
            if not category or category.household_id != household_id:
                raise NotFoundRequest()
            category.checkAuthorized()
            expense.category = category
    if "exclude_from_statistics" in args:
        expense.exclude_from_statistics = args["exclude_from_statistics"]
    expense.paid_by_id = member.user_id
    expense.save()
    member.expense_balance = (member.expense_balance or 0) + expense.amount
    member.save()
    factor_sum = 0
    for user_data in args["paid_for"]:
        if HouseholdMember.find_by_ids(household_id, user_data["id"]):
            factor_sum += user_data["factor"]
    for user_data in args["paid_for"]:
        member_for = HouseholdMember.find_by_ids(household_id, user_data["id"])
        if member_for:
            con = ExpensePaidFor(
                factor=user_data["factor"],
            )
            con.user_id = member_for.user_id
            con.expense = expense
            con.member_version = member_for.member_version
            con.save()
            member_for.expense_balance = (member_for.expense_balance or 0) - (
                con.factor / factor_sum
            ) * expense.amount
            member_for.save()
    return jsonify(expense.obj_to_dict())


@expense.route("/<int:id>", methods=["POST"])
@jwt_required()
@validate_args(UpdateExpense)
def updateExpense(args, id):  # noqa: C901
    expense = Expense.find_by_id(id)
    if not expense:
        raise NotFoundRequest()
    expense.checkAuthorized()

    needsRecalculate = False

    if "name" in args:
        expense.name = args["name"]
    if "amount" in args:
        if args["amount"] != expense.amount:
            needsRecalculate = True
        expense.amount = args["amount"]
    if "description" in args:
        expense.description = args["description"]
    if "date" in args:
        expense.date = datetime.fromtimestamp(args["date"] / 1000, timezone.utc)
        household = Household.find_by_id(expense.household_id)
        expense.family_month = family_month_key(
            expense.date, household.timezone if household else None
        )
    if "photo" in args and args["photo"] != expense.photo:
        expense.photo = file_has_access_or_download(args["photo"], expense.photo)
    if "category" in args:
        if args["category"] is not None:
            category = ExpenseCategory.find_by_id(args["category"])
            if not category or category.household_id != expense.household_id:
                raise NotFoundRequest()
            expense.category = category
        else:
            expense.category = None
    if "exclude_from_statistics" in args:
        expense.exclude_from_statistics = args["exclude_from_statistics"]
    if "paid_by" in args:
        member = HouseholdMember.find_by_ids(
            expense.household_id, args["paid_by"]["id"]
        )
        if member:
            if member.user_id != expense.paid_by_id:
                needsRecalculate = True
            expense.paid_by_id = member.user_id
    expense.save()
    if "paid_for" in args:
        for con in expense.paid_for:
            user_ids = [e["id"] for e in args["paid_for"]]
            if con.user.id not in user_ids:
                needsRecalculate = True
                con.delete()
        for user_data in args["paid_for"]:
            member = HouseholdMember.find_by_ids(expense.household_id, user_data["id"])
            if member:
                con = ExpensePaidFor.find_by_ids(expense.id, member.user_id)
                if con:
                    if "factor" in user_data and user_data["factor"]:
                        if con.factor != user_data["factor"]:
                            needsRecalculate = True
                        con.factor = user_data["factor"]
                else:
                    needsRecalculate = True
                    con = ExpensePaidFor(
                        factor=user_data["factor"],
                    )
                    con.expense = expense
                    con.user_id = member.user_id
                    con.member_version = member.member_version
                con.save()
    if needsRecalculate:
        recalculateBalances(
            expense.household_id,
            actor_user_id=current_user.id,
            reason="expense_updated",
        )
    return jsonify(expense.obj_to_dict())


@expense.route("/<int:id>", methods=["DELETE"])
@jwt_required()
def deleteExpenseById(id):
    expense = Expense.find_by_id(id)
    if not expense:
        raise NotFoundRequest()
    expense.checkAuthorized()

    expense.delete()
    recalculateBalances(
        expense.household_id,
        actor_user_id=current_user.id,
        reason="expense_deleted",
    )
    return jsonify({"msg": "DONE"})


@expenseHousehold.route("/recalculate-balances")
@jwt_required()
@authorize_household(required=RequiredRights.ADMIN)
def calculateBalances(household_id):
    result = recalculateBalances(
        household_id,
        actor_user_id=current_user.id,
        reason="manual_recalculate",
    )
    return jsonify({"msg": "DONE", **result})


@expenseHousehold.route("/ledger-audit", methods=["GET"])
@jwt_required()
@authorize_household(required=RequiredRights.ADMIN)
def getLedgerAudit(household_id):
    audits = (
        LedgerAudit.query.filter_by(household_id=household_id)
        .order_by(LedgerAudit.id.desc())
        .limit(200)
        .all()
    )
    return jsonify([audit.obj_to_dict() for audit in audits])


@expenseHousehold.route("/categories", methods=["GET"])
@jwt_required()
@authorize_household()
def getExpenseCategories(household_id):
    return jsonify(
        [
            e.obj_to_dict()
            for e in ExpenseCategory.all_from_household_by_name(household_id)
        ]
    )


@expenseHousehold.route("/overview", methods=["GET"])
@jwt_required()
@authorize_household()
@validate_args(GetExpenseOverview)
def getExpenseOverview(args, household_id):
    steps = args["steps"] if "steps" in args else 5
    frame = args["frame"] if "frame" in args and args["frame"] is not None else 2
    page = args["page"] if "page" in args and args["page"] is not None else 0
    household = Household.find_by_id(household_id)
    family_timezone = household.timezone if household else None
    ledger_version = household.ledger_version if household else 1
    now = datetime.now(timezone.utc)
    personal_user_id = current_user.id if args.get("view") == 1 else None

    by_step: dict[int, dict] = {}
    for step_ago in range(page * steps, steps + page * steps):
        period_start, period_end, _ = family_period_bounds(
            frame,
            step_ago,
            now=now,
            timezone_name=family_timezone,
        )
        query_start = period_start.replace(tzinfo=None)
        query_end = period_end.replace(tzinfo=None)
        expenses = (
            Expense.query.filter(
                Expense.household_id == household_id,
                Expense.exclude_from_statistics == False,  # noqa: E712
                Expense.date >= query_start,
                Expense.date < query_end,
            )
            .options(selectinload(Expense.paid_for))
            .all()
        )
        rows = [
            {
                "id": expense.id,
                "amount": expense.amount,
                "date": expense.date,
                "category_id": expense.category_id,
                "exclude_from_statistics": expense.exclude_from_statistics,
                "paid_for": [
                    {"user_id": paid_for.user_id, "factor": paid_for.factor}
                    for paid_for in expense.paid_for
                ],
            }
            for expense in expenses
        ]
        overview = summarize_overview_entries(
            rows,
            timezone_name=family_timezone,
            frame=frame,
            step_ago=step_ago,
            now=now,
            personal_user_id=personal_user_id,
        )
        overview["ledger_version"] = ledger_version
        by_step[step_ago] = overview

    return jsonify(by_step)


@expenseHousehold.route("/categories", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(AddExpenseCategory)
def addExpenseCategory(args, household_id):
    category = ExpenseCategory()
    category.name = args["name"]
    category.color = args["color"]
    if "budget" in args:
        category.budget = args["budget"]
    category.household_id = household_id
    category.save()
    return jsonify(category.obj_to_dict())


@expense.route("/categories/<int:id>", methods=["DELETE"])
@jwt_required()
def deleteExpenseCategoryById(id):
    category = ExpenseCategory.find_by_id(id)
    if not category:
        raise NotFoundRequest()
    category.checkAuthorized()
    category.delete()
    return jsonify({"msg": "DONE"})


@expense.route("/categories/<int:id>", methods=["POST"])
@jwt_required()
@validate_args(UpdateExpenseCategory)
def updateExpenseCategory(args, id):
    category = ExpenseCategory.find_by_id(id)
    if not category:
        raise NotFoundRequest()
    category.checkAuthorized()

    if "name" in args:
        category.name = args["name"]
    if "color" in args:
        category.color = args["color"]
    if "budget" in args:
        category.budget = args["budget"]

    category.save()

    if "merge_category_id" in args and args["merge_category_id"] != id:
        mergeCategory = ExpenseCategory.find_by_id(args["merge_category_id"])
        if mergeCategory:
            mergeCategory.checkAuthorized()
            category.merge(mergeCategory)

    return jsonify(category.obj_to_dict())
