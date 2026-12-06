from marshmallow import fields, Schema, EXCLUDE, ValidationError

from app.util.family_expense_ledger import normalize_timezone


def validate_family_timezone(value: str) -> None:
    try:
        normalize_timezone(value)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


class AddHousehold(Schema):
    class Meta:
        unknown = EXCLUDE

    name = fields.String(required=True, validate=lambda a: a and not a.isspace())
    photo = fields.String()
    link = fields.String()
    description = fields.String()
    language = fields.String()
    currency = fields.String()
    timezone = fields.String(validate=validate_family_timezone)
    planner_feature = fields.Boolean()
    expenses_feature = fields.Boolean()
    view_ordering = fields.List(fields.String)
    member = fields.List(fields.Integer)


class UpdateHousehold(Schema):
    class Meta:
        unknown = EXCLUDE

    name = fields.String(validate=lambda a: a and not a.isspace())
    photo = fields.String()
    link = fields.String()
    description = fields.String()
    language = fields.String()
    currency = fields.String()
    timezone = fields.String(validate=validate_family_timezone)
    planner_feature = fields.Boolean()
    expenses_feature = fields.Boolean()
    view_ordering = fields.List(fields.String)


class UpdateHouseholdMember(Schema):
    class Meta:
        unknown = EXCLUDE

    admin = fields.Boolean()
