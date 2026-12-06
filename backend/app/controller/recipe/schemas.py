from marshmallow import EXCLUDE, Schema, fields, validate


class AddRecipe(Schema):
    class Meta:
        unknown = EXCLUDE

    class RecipeItem(Schema):
        name = fields.String(required=True, validate=lambda a: a and not a.isspace())
        description = fields.String(load_default="")
        optional = fields.Boolean(load_default=True)

    name = fields.String(required=True, validate=lambda a: a and not a.isspace())
    description = fields.String(validate=lambda a: a is not None)
    time = fields.Integer(validate=lambda a: a >= 0)
    cook_time = fields.Integer(validate=lambda a: a >= 0)
    prep_time = fields.Integer(validate=lambda a: a >= 0)
    yields = fields.Integer(validate=lambda a: a >= 0)
    source = fields.String()
    server_curated = fields.Boolean()
    photo = fields.String()
    visibility = fields.Integer(validate=lambda a: a >= 0)
    scrape_draft_id = fields.Integer(validate=lambda a: a > 0)
    items = fields.List(fields.Nested(RecipeItem()))
    tags = fields.List(fields.String())


class UpdateRecipe(Schema):
    class Meta:
        unknown = EXCLUDE

    class RecipeItem(Schema):
        name = fields.String(required=True, validate=lambda a: a and not a.isspace())
        description = fields.String()
        optional = fields.Boolean(load_default=True)

    name = fields.String(validate=lambda a: a and not a.isspace())
    description = fields.String(validate=lambda a: a is not None)
    time = fields.Integer(validate=lambda a: a >= 0)
    cook_time = fields.Integer(validate=lambda a: a >= 0)
    prep_time = fields.Integer(validate=lambda a: a >= 0)
    yields = fields.Integer(validate=lambda a: a >= 0)
    source = fields.String()
    server_curated = fields.Boolean()
    photo = fields.String()
    visibility = fields.Integer(validate=lambda a: a >= 0)
    items = fields.List(fields.Nested(RecipeItem()))
    tags = fields.List(fields.String())


class SearchByNameRequest(Schema):
    query = fields.String(required=True, validate=lambda a: a and not a.isspace())
    page = fields.Integer(validate=lambda a: a >= 0, load_default=0)
    language = fields.String()
    only_ids = fields.Boolean(
        load_default=False,
    )


class SearchByTagRequest(Schema):
    tag = fields.String(required=True, validate=lambda a: a and not a.isspace())
    page = fields.Integer(validate=lambda a: a >= 0, load_default=0)
    language = fields.String()


class GetAllFilterRequest(Schema):
    filter = fields.List(fields.String())


class AddItemByName(Schema):
    name = fields.String(required=True)
    description = fields.String()


class RemoveItem(Schema):
    item_id = fields.Integer(
        required=True,
    )


class ScrapeRecipe(Schema):
    url = fields.String(required=True, validate=lambda a: a and not a.isspace())
    stream = fields.Boolean(load_default=False)
    request_id = fields.String(validate=validate.Length(max=64))
    draft_id = fields.Integer(validate=lambda a: a > 0)
    parent_request_id = fields.String(validate=validate.Length(max=64))


class UpdateScrapeDraft(Schema):
    class Meta:
        unknown = EXCLUDE

    recipe = fields.Dict()
    items = fields.Dict()
    edited_fields = fields.List(fields.String())
    edited_item_keys = fields.List(fields.String())
    confirm_steps = fields.Boolean(load_default=False)


class ConvertScrapeDraft(Schema):
    class Meta:
        unknown = EXCLUDE

    recipe = fields.Dict()
    items = fields.Dict()
    edited_fields = fields.List(fields.String())
    edited_item_keys = fields.List(fields.String())
    confirm_steps = fields.Boolean(load_default=False)


class GenerateRecipe(Schema):
    class Message(Schema):
        role = fields.String(
            required=True, validate=validate.OneOf(["user", "assistant"])
        )
        content = fields.String(required=True, validate=validate.Length(1, 20000))

    messages = fields.List(
        fields.Nested(Message()), required=True, validate=validate.Length(1, 50)
    )


class SuggestionsRecipe(Schema):
    language = fields.String()
