from marshmallow import fields, Schema, EXCLUDE
from marshmallow.validate import Range


class AddPlannedRecipe(Schema):
    class Meta:
        unknown = EXCLUDE

    recipe_id = fields.Integer(
        required=True,
    )
    cooking_date = fields.Integer()
    day = fields.Integer(
        validate=Range(min=0, min_inclusive=True, max=6, max_inclusive=True)
    )
    yields = fields.Integer()


class RemovePlannedRecipe(Schema):
    class Meta:
        unknown = EXCLUDE

    cooking_date = fields.Integer()
    day = fields.Integer(
        validate=Range(min=0, min_inclusive=True, max=6, max_inclusive=True)
    )


class ReplacePlannedRecipe(Schema):
    """Replace the plan reference of one date slot with another recipe.

    The slot identity is the household + cooking date; ``old_recipe_id``
    identifies the reference currently hanging on that date and is removed
    atomically while ``new_recipe_id`` takes its place.  User shopping list
    entries that were added manually are unrelated to the planner reference
    and are never touched by this operation.
    """

    class Meta:
        unknown = EXCLUDE

    old_recipe_id = fields.Integer(required=True)
    new_recipe_id = fields.Integer(required=True)
    cooking_date = fields.Integer()
    day = fields.Integer(
        validate=Range(min=0, min_inclusive=True, max=6, max_inclusive=True)
    )
    yields = fields.Integer()
