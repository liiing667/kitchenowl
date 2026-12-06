import re

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    request,
    stream_with_context,
)
from flask_jwt_extended import current_user, jwt_required
from sqlalchemy import desc, func

from app import db
from app.config import FRONT_URL
from app.errors import NotFoundRequest
from app.helpers import authorize_household, validate_args
from app.models import (
    Household,
    Item,
    Recipe,
    RecipeItems,
    RecipeScrapeDraft,
    RecipeTags,
    Tag,
)
from app.models.recipe import RecipeVisibility
from app.service import recipe_scrape_draft as scrape_draft_service
from app.service.file_has_access_or_download import file_has_access_or_download
from app.service.recipe_generation import LLM_RECIPE_GENERATION, generateRecipe
from app.service.recipe_scraping import scrape, scrapeStream

from .schemas import (
    AddRecipe,
    ConvertScrapeDraft,
    GenerateRecipe,
    GetAllFilterRequest,
    ScrapeRecipe,
    SearchByNameRequest,
    SearchByTagRequest,
    SuggestionsRecipe,
    UpdateRecipe,
    UpdateScrapeDraft,
)

recipe = Blueprint("recipe", __name__)
recipeHousehold = Blueprint("recipe", __name__)


@recipeHousehold.route("", methods=["GET"])
@jwt_required()
@authorize_household()
def getAllRecipes(household_id):
    return jsonify(
        [e.obj_to_full_dict() for e in Recipe.all_from_household_by_name(household_id)]
    )


@recipeHousehold.route("/newest/<int:page>", methods=["GET"])
@jwt_required()
def getNewesetPublicRecipesOfHousehold(household_id, page):
    return jsonify(
        [
            e.obj_to_public_dict()
            for e in Recipe.query.join(Recipe.household)
            .filter(
                Recipe.household_id == household_id,
                Recipe.visibility == RecipeVisibility.PUBLIC,
            )
            .order_by(desc(Recipe.id))
            .offset(page * 10)
            .limit(10)
            .all()
        ]
    )


@recipe.route("/<int:id>", methods=["GET"])
@jwt_required(optional=True)
def getRecipeById(id):
    recipe = Recipe.find_by_id(id)
    if not recipe:
        raise NotFoundRequest()
    if recipe.visibility == RecipeVisibility.PRIVATE:
        recipe.checkAuthorized()
        return jsonify(recipe.obj_to_full_dict())

    if recipe.isAuthorized():
        return jsonify(recipe.obj_to_full_dict())

    return jsonify(recipe.obj_to_public_dict())


@recipeHousehold.route("", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(AddRecipe)
def addRecipe(args, household_id):
    scrape_draft = None
    if "scrape_draft_id" in args:
        scrape_draft = RecipeScrapeDraft.find_by_id(args["scrape_draft_id"])
        if not scrape_draft or scrape_draft.household_id != household_id:
            raise NotFoundRequest()
        if scrape_draft.recipe_id:
            # A retry/save for the same identity must not create a second
            # same-name recipe or split ingredient bindings.
            existing_recipe = Recipe.find_by_id(scrape_draft.recipe_id)
            if existing_recipe:
                return jsonify(existing_recipe.obj_to_full_dict())

    recipe = Recipe()
    recipe.name = args["name"].strip()[:128]
    recipe.description = args["description"]
    recipe.household_id = household_id
    if "time" in args:
        recipe.time = args["time"]
    if "cook_time" in args:
        recipe.cook_time = args["cook_time"]
    if "prep_time" in args:
        recipe.prep_time = args["prep_time"]
    if "yields" in args:
        recipe.yields = args["yields"]
    if "source" in args:
        recipe.source = args["source"]
        localMatch = re.match(
            r"(kitchenowl:\/\/|"
            + re.escape((FRONT_URL or "").removesuffix("/"))
            + r")\/recipe\/(\d+)",
            recipe.source,
        )
        if localMatch:
            # Local recipe
            sourceRecipe = Recipe.find_by_id(int(localMatch.group(2)))
            if sourceRecipe:
                sourceRecipe.server_scrapes = sourceRecipe.server_scrapes + 1
                sourceRecipe.save()
    if "visibility" in args:
        recipe.visibility = RecipeVisibility(args["visibility"])
    if "photo" in args and args["photo"] != recipe.photo:
        recipe.photo = file_has_access_or_download(args["photo"], recipe.photo)
    if "server_curated" in args and current_user.admin:
        recipe.server_curated = args["server_curated"]
    recipe.save()
    if "items" in args:
        for recipeItem in args["items"]:
            item = Item.find_by_name(household_id, recipeItem["name"])
            if not item:
                item = Item.create_by_name(household_id, recipeItem["name"])
            con = RecipeItems(
                description=recipeItem["description"], optional=recipeItem["optional"]
            )
            con.item = item
            con.recipe = recipe
            con.save()
    if "tags" in args:
        for tagName in args["tags"]:
            tag = Tag.find_by_name(household_id, tagName)
            if not tag:
                tag = Tag.create_by_name(household_id, tagName)
            con = RecipeTags()
            con.tag = tag
            con.recipe = recipe
            con.save()
    if scrape_draft is not None:
        scrape_draft_service.bind_recipe(scrape_draft, recipe)
    return jsonify(recipe.obj_to_full_dict())


@recipe.route("/<int:id>", methods=["POST"])
@jwt_required()
@validate_args(UpdateRecipe)
def updateRecipe(args, id):  # noqa: C901
    recipe = Recipe.find_by_id(id)
    if not recipe:
        raise NotFoundRequest()
    recipe.checkAuthorized()

    if "name" in args:
        recipe.name = args["name"].strip()[:128]
    if "description" in args:
        recipe.description = args["description"]
    if "time" in args:
        recipe.time = args["time"]
    if "cook_time" in args:
        recipe.cook_time = args["cook_time"]
    if "prep_time" in args:
        recipe.prep_time = args["prep_time"]
    if "yields" in args:
        recipe.yields = args["yields"]
    if "source" in args:
        recipe.source = args["source"]
    if "visibility" in args:
        recipe.visibility = RecipeVisibility(args["visibility"])
    if "photo" in args and args["photo"] != recipe.photo:
        recipe.photo = file_has_access_or_download(args["photo"], recipe.photo)
    if "server_curated" in args and current_user.admin:
        recipe.server_curated = args["server_curated"]
    recipe.save()
    if "items" in args:
        for con in recipe.items:
            item_names = [e["name"] for e in args["items"]]
            if con.item.name not in item_names:
                con.delete()
        for recipeItem in args["items"]:
            item = Item.find_by_name(recipe.household_id, recipeItem["name"])
            if not item:
                item = Item.create_by_name(recipe.household_id, recipeItem["name"])
            con = RecipeItems.find_by_ids(recipe.id, item.id)
            if con:
                if "description" in recipeItem:
                    con.description = recipeItem["description"]
                if "optional" in recipeItem:
                    con.optional = recipeItem["optional"]
            else:
                con = RecipeItems(
                    description=recipeItem["description"],
                    optional=recipeItem["optional"],
                )
            con.item = item
            con.recipe = recipe
            con.save()
    if "tags" in args:
        for con in recipe.tags:
            if con.tag.name not in args["tags"]:
                con.delete()
        for recipeTag in args["tags"]:
            tag = Tag.find_by_name(recipe.household_id, recipeTag)
            if not tag:
                tag = Tag.create_by_name(recipe.household_id, recipeTag)
            con = RecipeTags.find_by_ids(recipe.id, tag.id)
            if not con:
                con = RecipeTags()
                con.tag = tag
                con.recipe = recipe
                con.save()
    return jsonify(recipe.obj_to_full_dict())


@recipe.route("/<int:id>", methods=["DELETE"])
@jwt_required()
def deleteRecipeById(id):
    recipe = Recipe.find_by_id(id)
    if not recipe:
        raise NotFoundRequest()
    recipe.checkAuthorized()
    recipe.delete()
    return jsonify({"msg": "DONE"})


@recipeHousehold.route("/search", methods=["GET"])
@jwt_required()
@authorize_household()
@validate_args(SearchByNameRequest)
def searchRecipeInHouseholdByName(args, household_id):
    if "only_ids" in args and args["only_ids"]:
        return jsonify([e.id for e in Recipe.search_name(args["query"], household_id)])
    return jsonify(
        [e.obj_to_full_dict() for e in Recipe.search_name(args["query"], household_id)]
    )


@recipeHousehold.route("/filter", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(GetAllFilterRequest)
def getAllFiltered(args, household_id):
    return jsonify(
        [
            e.obj_to_full_dict()
            for e in Recipe.all_by_name_with_filter(household_id, args["filter"])
        ]
    )


@recipeHousehold.route("/scrape-drafts", methods=["GET"])
@jwt_required()
@authorize_household()
def get_scrape_drafts(household_id):
    drafts = (
        RecipeScrapeDraft.query.filter_by(household_id=household_id)
        .order_by(RecipeScrapeDraft.id.desc())
        .all()
    )
    return jsonify([draft.obj_to_draft_dict() for draft in drafts])


@recipeHousehold.route("/scrape-drafts/<int:draft_id>", methods=["GET"])
@jwt_required()
@authorize_household()
def get_scrape_draft(household_id, draft_id):
    draft = RecipeScrapeDraft.find_by_id(draft_id)
    if not draft or draft.household_id != household_id:
        raise NotFoundRequest()
    draft.checkAuthorized()
    return jsonify(draft.obj_to_draft_dict())


@recipeHousehold.route("/scrape-drafts/<int:draft_id>", methods=["PATCH"])
@jwt_required()
@authorize_household()
@validate_args(UpdateScrapeDraft)
def update_scrape_draft(args, household_id, draft_id):
    draft = RecipeScrapeDraft.find_by_id(draft_id)
    if not draft or draft.household_id != household_id:
        raise NotFoundRequest()
    draft.checkAuthorized()
    scrape_draft_service.apply_client_update(
        draft,
        recipe=args.get("recipe"),
        items=args.get("items"),
        edited_fields=args.get("edited_fields"),
        edited_item_keys=args.get("edited_item_keys"),
        confirm_steps=args.get("confirm_steps", False),
    )
    return jsonify(draft.obj_to_draft_dict())


@recipeHousehold.route("/scrape-drafts/<int:draft_id>/convert", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(ConvertScrapeDraft)
def convert_scrape_draft(args, household_id, draft_id):
    draft = RecipeScrapeDraft.find_by_id(draft_id)
    if not draft or draft.household_id != household_id:
        raise NotFoundRequest()
    draft.checkAuthorized()
    if (
        args.get("recipe") is not None
        or args.get("items") is not None
        or args.get("edited_fields")
        or args.get("edited_item_keys")
        or args.get("confirm_steps")
    ):
        scrape_draft_service.apply_client_update(
            draft,
            recipe=args.get("recipe"),
            items=args.get("items"),
            edited_fields=args.get("edited_fields"),
            edited_item_keys=args.get("edited_item_keys"),
            confirm_steps=args.get("confirm_steps", False),
        )
    recipe = scrape_draft_service.convert_draft_to_recipe(draft)
    return jsonify(recipe.obj_to_full_dict())


@recipeHousehold.route("/scrape", methods=["GET", "POST"])
@jwt_required()
@authorize_household()
@validate_args(ScrapeRecipe)
def scrapeRecipe(args, household_id):
    household = Household.find_by_id(household_id)
    if not household:
        raise NotFoundRequest()

    draft, scrape_request = scrape_draft_service.prepare_attempt(
        household_id,
        args["url"],
        request_id=args.get("request_id"),
        draft_id=args.get("draft_id"),
        parent_request_id=args.get("parent_request_id"),
    )
    identity = {
        "draft_id": draft.id,
        "scrape_request_id": scrape_request.request_id,
        "root_request_id": draft.root_request_id,
    }

    accept = request.headers.get("Accept", "")
    if (
        args.get("stream")
        or "text/event-stream" in accept
        or "application/x-ndjson" in accept
    ):
        is_ndjson = "application/x-ndjson" in accept

        def encode_event(event: dict) -> str:
            payload = current_app.json.dumps(event)
            return f"{payload}\n" if is_ndjson else f"data: {payload}\n\n"

        def generate():
            gen = scrapeStream(args["url"], household)
            res = None
            try:
                while True:
                    event = next(gen)
                    yield encode_event(event)
            except StopIteration as e:
                res = e.value
            except Exception as exc:
                current_app.logger.exception("Streaming recipe scrape failed")
                scrape_draft_service.record_failure(draft, scrape_request, exc)
                yield encode_event(
                    {
                        "status": "error",
                        "msg": "Recipe scraping failed",
                        **identity,
                    }
                )
                return

            if res:
                try:
                    data = scrape_draft_service.apply_scrape_result(
                        draft, scrape_request, res
                    )
                except Exception as exc:
                    current_app.logger.exception("Failed to merge scrape draft")
                    scrape_draft_service.record_failure(draft, scrape_request, exc)
                    yield encode_event(
                        {
                            "status": "error",
                            "msg": "Recipe scraping failed",
                            **identity,
                        }
                    )
                    return
                final_event = {"status": "done", "data": data}
            else:
                scrape_draft_service.record_failure(
                    draft, scrape_request, "Unsupported website"
                )
                final_event = {
                    "status": "error",
                    "msg": "Unsupported website",
                    **identity,
                }
            yield encode_event(final_event)

        return Response(
            stream_with_context(generate()),
            mimetype="application/x-ndjson" if is_ndjson else "text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    try:
        res = scrape(args["url"], household)
    except Exception as exc:
        current_app.logger.exception("Recipe scrape failed")
        scrape_draft_service.record_failure(draft, scrape_request, exc)
        return jsonify({"msg": "Recipe scraping failed", **identity}), 500

    if res:
        data = scrape_draft_service.apply_scrape_result(draft, scrape_request, res)
        return jsonify(data)

    scrape_draft_service.record_failure(draft, scrape_request, "Unsupported website")
    return jsonify({"msg": "Unsupported website", **identity}), 400


@recipeHousehold.route("/generate", methods=["POST"])
@jwt_required()
@authorize_household()
@validate_args(GenerateRecipe)
def generateRecipeWithLLM(args, household_id):
    if not LLM_RECIPE_GENERATION:
        raise NotFoundRequest()
    household = Household.find_by_id(household_id)
    if not household:
        raise NotFoundRequest()

    try:
        return jsonify(generateRecipe(args["messages"], household))
    except Exception:
        current_app.logger.exception("Recipe generation failed")
        return "Recipe generation failed", 400


@recipe.route("/discover", methods=["GET"])
@jwt_required()
@validate_args(SuggestionsRecipe)
def suggestedRecipes(args):
    queryFilter = [Recipe.visibility == RecipeVisibility.PUBLIC]

    if "language" in args:
        queryFilter.append(Household.language == args["language"])

    tags = (
        RecipeTags.query.join(RecipeTags.tag)
        .join(RecipeTags.recipe)
        .join(Recipe.household)
        .with_entities(Tag.name, func.count().label("count"))
        .filter(*queryFilter)
        .group_by(Tag.name)
        .order_by(desc("count"))
        .limit(10)
        .all()
    )

    return jsonify(
        {
            "popular_tags": [e.name for e in tags],
            "curated": [
                e.obj_to_public_dict()
                for e in Recipe.query.join(Recipe.household)
                .filter(*queryFilter)
                .filter(Recipe.server_curated)
                .order_by(desc(Recipe.id))
                .limit(10)
                .all()
            ],
            "popular": [
                e.obj_to_public_dict()
                for e in Recipe.query.join(Recipe.household)
                .filter(*queryFilter)
                .order_by(
                    desc(Recipe.server_scrapes), Recipe.server_curated, desc(Recipe.id)
                )
                .limit(10)
                .all()
            ],
            "newest": [
                e.obj_to_public_dict()
                for e in Recipe.query.join(Recipe.household)
                .filter(*queryFilter)
                .order_by(desc(Recipe.id))
                .limit(10)
                .all()
            ],
        }
    )


@recipe.route("/discover/curated/<int:page>", methods=["GET"])
@jwt_required()
@validate_args(SuggestionsRecipe)
def curatedRecipes(args, page):
    queryFilter = [Recipe.visibility == RecipeVisibility.PUBLIC]

    if "language" in args:
        queryFilter.append(Household.language == args["language"])

    return jsonify(
        [
            e.obj_to_public_dict()
            for e in Recipe.query.join(Recipe.household)
            .filter(*queryFilter)
            .filter(Recipe.server_curated)
            .order_by(desc(Recipe.id))
            .offset(page * 10)
            .limit(10)
            .all()
        ]
    )


@recipe.route("/discover/popular/<int:page>", methods=["GET"])
@jwt_required()
@validate_args(SuggestionsRecipe)
def popularRecipes(args, page):
    queryFilter = [Recipe.visibility == RecipeVisibility.PUBLIC]

    if "language" in args:
        queryFilter.append(Household.language == args["language"])

    return jsonify(
        [
            e.obj_to_public_dict()
            for e in Recipe.query.join(Recipe.household)
            .filter(*queryFilter)
            .order_by(
                desc(Recipe.server_scrapes), Recipe.server_curated, desc(Recipe.id)
            )
            .offset(page * 10)
            .limit(10)
            .all()
        ]
    )


@recipe.route("/discover/newest/<int:page>", methods=["GET"])
@jwt_required()
@validate_args(SuggestionsRecipe)
def newestRecipes(args, page):
    queryFilter = [Recipe.visibility == RecipeVisibility.PUBLIC]

    if "language" in args:
        queryFilter.append(Household.language == args["language"])

    return jsonify(
        [
            e.obj_to_public_dict()
            for e in Recipe.query.join(Recipe.household)
            .filter(*queryFilter)
            .order_by(desc(Recipe.id))
            .offset(page * 10)
            .limit(10)
            .all()
        ]
    )


@recipe.route("/search", methods=["GET"])
@jwt_required()
@validate_args(SearchByNameRequest)
def searchAllRecipeByName(args):
    if "only_ids" in args and args["only_ids"]:
        return jsonify(
            [
                e.id
                for e in Recipe.search_name(
                    args["query"],
                    page=args["page"],
                    language=args["language"] if "language" in args else None,
                )
            ]
        )
    return jsonify(
        [
            e.obj_to_full_dict()
            for e in Recipe.search_name(
                args["query"],
                page=args["page"],
                language=args["language"] if "language" in args else None,
            )
        ]
    )


@recipe.route("/search-tag", methods=["GET"])
@jwt_required()
@validate_args(SearchByTagRequest)
def searchAllRecipeByTag(args):
    query = Recipe.query.filter(
        Recipe.visibility == RecipeVisibility.PUBLIC,
        Recipe.tags.any(
            RecipeTags.tag_id.in_(
                db.session.query(Tag.id)
                .filter(Tag.name == args["tag"])
                .scalar_subquery()
            )
        ),
    )
    if "language" in args:
        query = query.join(Recipe.household).filter(
            Household.language == args["language"]
        )

    return jsonify(
        [
            e.obj_to_full_dict()
            for e in query.order_by(Recipe.name)
            .offset(args["page"] * 10)
            .limit(10)
            .all()
        ]
    )
