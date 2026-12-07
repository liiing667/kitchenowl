from app.helpers import validate_args, authorize_household
from flask import jsonify, Blueprint
from app.errors import InvalidUsage, NotFoundRequest
import app.util.description_splitter as description_splitter
from flask_jwt_extended import jwt_required
from app.models import Item, ItemAlias, RecipeItems, Recipe, Category
from app.service.item_identity import (
    ItemIdentityError,
    ItemIdentityCycleError,
    ensure_merge_allowed,
)
from app.service.item_identity_service import (
    alias_edges_for_household,
    classify_household_item_name,
    merge_item_identities,
    purchase_trend_for_history,
)
from .schemas import (
    AddItem,
    ItemNameClassificationRequest,
    ItemPurchaseTrendRequest,
    MergeItemRequest,
    SearchByNameRequest,
    UpdateItem,
)

item = Blueprint("item", __name__)
itemHousehold = Blueprint("item", __name__)


@itemHousehold.route("", methods=["GET"])
@jwt_required()
@authorize_household()
def getAllItems(household_id):
    return jsonify(
        [e.obj_to_dict() for e in Item.all_from_household_by_name(household_id)]
    )


@item.route("/<int:id>", methods=["GET"])
@jwt_required()
def getItem(id):
    item = Item.find_by_id(id)
    if not item:
        raise NotFoundRequest()
    item.checkAuthorized()
    return jsonify(item.obj_to_dict())


@item.route("/<int:id>/recipes", methods=["GET"])
@jwt_required()
def getItemRecipes(id):
    item = Item.find_by_id(id)
    if not item:
        raise NotFoundRequest()
    item.checkAuthorized()
    recipe = (
        RecipeItems.query.filter(RecipeItems.item_id == id)
        .join(RecipeItems.recipe)  # noqa
        .order_by(Recipe.name)
        .all()
    )
    return jsonify([e.obj_to_recipe_dict() for e in recipe])


@item.route("/<int:id>", methods=["DELETE"])
@jwt_required()
def deleteItemById(id):
    item = Item.find_by_id(id)
    if not item:
        raise NotFoundRequest()
    item.checkAuthorized()
    item.delete()
    return jsonify({"msg": "DONE"})


@itemHousehold.route("/search", methods=["GET"])
@jwt_required()
@authorize_household()
@validate_args(SearchByNameRequest)
def searchItemByName(args, household_id):
    query, description = description_splitter.split(args["query"])
    return jsonify(
        [
            e.obj_to_dict() | {"description": description}
            for e in Item.search_name(query, household_id)
        ]
    )


@itemHousehold.route("/merge", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(MergeItemRequest)
def mergeHouseholdItems(args, household_id):
    source_id = args["source_item_id"]
    target_id = args["target_item_id"]

    # Validate the graph before loading historical source ids.  A rejected
    # reverse merge may reference a retired source whose active Item row has
    # already been removed; the cycle guard is still the authoritative result.
    edges = alias_edges_for_household(household_id)
    try:
        ensure_merge_allowed(edges, source_id, target_id)
    except ItemIdentityCycleError as exc:
        return (
            jsonify(
                {
                    "msg": str(exc),
                    "cycle": list(exc.cycle),
                    "error": "alias_cycle",
                }
            ),
            409,
        )
    except ItemIdentityError as exc:
        raise InvalidUsage(str(exc))

    target = Item.find_by_id(target_id)
    source = Item.find_by_id(source_id)
    if (
        target is None
        or source is None
        or target.household_id != household_id
        or source.household_id != household_id
    ):
        raise NotFoundRequest()

    try:
        result = merge_item_identities(
            target,
            source,
            batch_id=args.get("merge_batch_id"),
            reason=args.get("reason", "manual_merge"),
        )
    except ItemIdentityCycleError as exc:
        return (
            jsonify(
                {
                    "msg": str(exc),
                    "cycle": list(exc.cycle),
                    "error": "alias_cycle",
                }
            ),
            409,
        )
    except ItemIdentityError as exc:
        raise InvalidUsage(str(exc))

    return jsonify(
        {
            "target": target.obj_to_dict(),
            "alias": result.alias.obj_to_dict(),
            "merge_counts": result.counts,
        }
    )


@itemHousehold.route("/aliases", methods=["GET"])
@jwt_required()
@authorize_household()
def getItemAliases(household_id):
    return jsonify(
        [alias.obj_to_dict() for alias in ItemAlias.all_from_household(household_id)]
    )


@itemHousehold.route("/classify", methods=["GET"])
@jwt_required()
@authorize_household()
@validate_args(ItemNameClassificationRequest)
def classifyHouseholdItemName(args, household_id):
    classification = classify_household_item_name(household_id, args["name"])
    return jsonify(classification or {"item_id": None, "match_type": None})


@itemHousehold.route("/purchase-trend", methods=["GET"])
@jwt_required()
@authorize_household()
@validate_args(ItemPurchaseTrendRequest)
def getItemPurchaseTrend(args, household_id):
    return jsonify(
        purchase_trend_for_history(household_id, bucket=args.get("bucket", "month"))
    )


@itemHousehold.route("", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(AddItem)
def addItem(args, household_id):
    name: str = args["name"].strip()[:128]
    if Item.find_by_name(household_id, name):
        raise InvalidUsage()

    item = Item(household_id=household_id, name=name)
    if "category" in args:
        if not args["category"]:
            item.category = None
        elif "id" in args["category"]:
            category = Category.find_by_id(args["category"]["id"])
            if not category or category.household_id != household_id:
                raise InvalidUsage()
            item.category = category
        else:
            raise InvalidUsage()
    if "icon" in args:
        item.icon = args["icon"]
    item.save()

    return jsonify(item.obj_to_dict())


@item.route("/<int:id>", methods=["POST"])
@jwt_required()
@validate_args(UpdateItem)
def updateItem(args, id):
    item = Item.find_by_id(id)
    if not item:
        raise NotFoundRequest()
    item.checkAuthorized()

    if "category" in args:
        if not args["category"]:
            item.category = None
        elif "id" in args["category"]:
            category = Category.find_by_id(args["category"]["id"])
            if not category or category.household_id != item.household_id:
                raise InvalidUsage()
            item.category = category
        else:
            raise InvalidUsage()
    if "icon" in args:
        item.icon = args["icon"]
    if "name" in args and args["name"] != item.name:
        newName: str = args["name"].strip()[:128]
        if not Item.find_by_name(item.household_id, newName):
            item.name = newName
    item.save()

    if "merge_item_id" in args and args["merge_item_id"] != id:
        mergeItem = Item.find_by_id(args["merge_item_id"])
        if mergeItem:
            try:
                item.merge(mergeItem)
            except ItemIdentityCycleError as exc:
                return (
                    jsonify(
                        {
                            "msg": str(exc),
                            "cycle": list(exc.cycle),
                            "error": "alias_cycle",
                        }
                    ),
                    409,
                )
            except ItemIdentityError as exc:
                raise InvalidUsage(str(exc))

    return jsonify(item.obj_to_dict())
