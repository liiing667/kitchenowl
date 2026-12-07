from app import app, db
from app.models import Item
from app.service.suggestion_scope import build_scope, current_catalog_version
import copy


def findItemOrdering(
    shopping_instances,
    household_id: int,
    shoppinglist_id: int | None = None,
):
    """Store the algorithmic ordering for one household's items.

    Items with an explicit ``manual_ordering`` keep their user-managed
    priority; the algorithm only writes to items of the given household so a
    job run can never touch another household's catalog.
    """
    scope_epoch = build_scope(
        household_id, None, shoppinglist_id, current_catalog_version(household_id)
    )
    app.logger.info(
        "item ordering job for household %s scope %s", household_id, scope_epoch
    )

    # sort the items according to each shopping course
    sorter = ItemSort()
    for items in shopping_instances:
        sorter.updateMatrix(items)
    order = sorter.topologicalSort()

    # store the ordering directly in each item
    algorithmic_ordinal = 0
    for item_id in order:
        item = Item.find_by_id(item_id)
        if item is None or item.household_id != household_id:
            # Household boundary: never overwrite another household's items.
            continue
        if item.manual_ordering:
            # Manual ordering always keeps priority over the algorithm.
            app.logger.info(
                "item %s keeps manual_ordering=%s", item.id, item.manual_ordering
            )
            continue
        algorithmic_ordinal += 1
        item.ordering = algorithmic_ordinal
        db.session.add(item)

    # commit changes to db
    db.session.commit()

    app.logger.info("new ordering was determined and stored in the database")


class ItemSort:
    def __init__(self):
        # stores the costs for ordering
        self.matrix = []
        # gives all items an index
        self.indices = []
        # stores index for each item (duplicates indices for faster access)
        self.item_dict = {}

        # determines decay rate (must be between 0 and 1)
        self.decay = 0.75

    def updateMatrix(self, lst: list):
        # extend matrix for unseed items
        for item in lst:
            if item not in self.indices:
                self.item_dict[item] = len(self.indices)
                self.indices.append(item)
                for row in self.matrix:
                    row.append(0)
                self.matrix.append([0 for i in range(len(self.indices))])

        # cost of ranking in current list
        cost = (1 - self.decay) / len(lst)

        # iterate the current list
        for i in range(len(lst)):
            index = self.item_dict[lst[i]]

            # decay old costs with factor decay
            self.matrix[index] = list(map(lambda x: x * self.decay, self.matrix[index]))

            # increase incoming cost for all preceeding items in the current list
            predecessors = lst[:i]
            for pred in predecessors:
                predIndex = self.item_dict[pred]
                self.matrix[index][predIndex] += cost

    def topologicalSort(self) -> list:
        mtx = copy.deepcopy(self.matrix)
        order = []

        for iter in range(len(mtx)):
            # cost of an item is the sum of its incoming costs
            costs = list(map(sum, mtx))

            # determine item minimal costs
            minIndex = 0
            for i in range(1, len(costs)):
                if costs[i] < costs[minIndex]:
                    minIndex = i
            order.append(minIndex)

            # remove influence of minimal item
            for row in mtx:
                row[minIndex] = 0

            # remove current minimal item from minimal spot
            # (maximal normal cost is 1, thus 2 is larger than all unconsidered items)
            mtx[minIndex][minIndex] = 2

        # convert the indices to items
        return list(map(lambda index: self.indices[index], order))
