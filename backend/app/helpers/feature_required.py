from enum import Enum
from functools import wraps

from app.errors import ForbiddenRequest
from app.models import Household


class HouseholdFeature(str, Enum):
    PLANNER = "planner_feature"
    EXPENSES = "expenses_feature"


def feature_required(feature: HouseholdFeature):
    """Block new write operations when the household feature is disabled.

    Existing data is never deleted by toggling a feature off and remains
    readable (and removable) through the regular endpoints; only creating new
    entries for the disabled feature is rejected.

    Must be applied inside an ``@authorize_household()`` protected route so
    that ``household_id`` is available in the view kwargs.
    """

    def wrapper(func):
        @wraps(func)
        def decorator(*args, **kwargs):
            if "household_id" not in kwargs:
                raise Exception("Wrong usage of feature_required")

            household = Household.find_by_id(kwargs["household_id"])
            if household is None or not getattr(household, feature.value, False):
                raise ForbiddenRequest(
                    f"The household {feature.name.lower()} feature is disabled"
                )

            return func(*args, **kwargs)

        return decorator

    return wrapper
