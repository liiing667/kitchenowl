from app import app, db
from app.models import Association, Item, SuggestionRun
from app.service.suggestion_scope import (
    STATUS_ACTIVE,
    STATUS_DIAGNOSTIC,
    STATUS_STALE,
    build_scope,
    current_catalog_version,
    scope_matches,
)


def findItemSuggestions(
    shopping_instances,
    household_id: int,
    shoppinglist_id: int | None = None,
    category_id: int | None = None,
):
    """Mine association rules for one household-scoped catalog version.

    The produced rules are tagged with the scope captured at job start.  If
    the category or the catalog changes while the job is running, the run and
    its rules are published as stale/diagnostic instead of becoming active
    suggestions for a scope that no longer exists.
    """
    if not shopping_instances or len(shopping_instances) == 0:
        return

    # Capture the scope before doing any work.
    start_version = current_catalog_version(household_id)
    start_epoch = build_scope(
        household_id, category_id, shoppinglist_id, start_version
    )
    run = SuggestionRun(
        household_id=household_id,
        shoppinglist_id=shoppinglist_id,
        category_id=category_id,
        catalog_version=start_version,
        suggestion_scope_epoch=start_epoch,
        instance_count=len(shopping_instances),
        status=STATUS_ACTIVE,
    )
    db.session.add(run)
    app.logger.info("suggestion run %s started for scope %s", run.id, start_epoch)

    # Imported on first use: pandas and mlxtend are only needed by this nightly job
    import pandas as pd
    from mlxtend.frequent_patterns import apriori
    from mlxtend.frequent_patterns import association_rules as arule
    from mlxtend.preprocessing import TransactionEncoder

    # prepare data set
    te = TransactionEncoder()
    te_ary = te.fit_transform(shopping_instances)
    store = pd.DataFrame(te_ary, columns=te.columns_)

    # compute the frequent itemsets with minimal support 0.1
    frequent_itemsets = apriori(store, min_support=0.001, use_colnames=True, max_len=2)
    app.logger.info("apriori finished")

    # extract support for single items
    single_items = frequent_itemsets[frequent_itemsets["itemsets"].apply(len) == 1]
    single_items.insert(
        0, "single", [list(tup)[0] for tup in single_items["itemsets"]], False
    )

    # store support values
    for index, row in single_items.iterrows():
        item_id = row["single"]
        item = Item.find_by_id(item_id)
        if item and item.household_id == household_id:
            item.support = row["support"]
            db.session.add(item)

    # commit changes to db
    db.session.commit()
    app.logger.info("frequency of single items was stored")

    # compute all association rules with lift > 1.2 and confidence > 0.1
    association_rules = arule(frequent_itemsets, metric="lift", min_threshold=1.2)
    association_rules = association_rules[association_rules["confidence"] > 0.1]

    # extract rules with single antecedent and single consequent
    single_rules = association_rules[
        (association_rules["antecedents"].apply(len) == 1)
        & (association_rules["consequents"].apply(len) == 1)
    ]
    single_rules.insert(
        0, "antecedent", [list(tup)[0] for tup in single_rules["antecedents"]], True
    )
    single_rules.insert(
        1, "consequent", [list(tup)[0] for tup in single_rules["consequents"]], True
    )

    # Previous rules of this household become diagnostic cache.  They are kept
    # for troubleshooting instead of being deleted and reused across scopes.
    # The demotion is committed together with the new rules in one transaction.
    Association.mark_household_diagnostic(household_id, commit=False)

    # store all new associations
    rule_count = 0
    for index, rule in single_rules.iterrows():
        antecedent = Item.find_by_id(rule["antecedent"])
        consequent = Item.find_by_id(rule["consequent"])
        if (
            antecedent is None
            or consequent is None
            or antecedent.household_id != household_id
            or consequent.household_id != household_id
        ):
            # Never persist rules that reach into another household.
            continue
        a = Association(
            antecedent_id=rule["antecedent"],
            consequent_id=rule["consequent"],
            support=rule["support"],
            confidence=rule["confidence"],
            lift=rule["lift"],
            household_id=household_id,
            shoppinglist_id=shoppinglist_id,
            category_id=category_id,
            suggestion_scope_epoch=start_epoch,
            catalog_version=start_version,
            status=STATUS_ACTIVE,
        )
        db.session.add(a)
        rule_count += 1

    # Re-validate the scope right before committing: a category edit or a
    # catalog change during mining invalidates the freshly computed rules.
    end_version = current_catalog_version(household_id)
    is_stale = not scope_matches(
        start_epoch,
        household_id,
        shoppinglist_id,
        category_id,
        end_version,
    )
    if is_stale:
        app.logger.warning(
            "suggestion run %s is stale: scope changed from %s to %s",
            run.id,
            start_version,
            end_version,
        )
        for association in Association.find_active_by_household(household_id):
            if association.suggestion_scope_epoch == start_epoch:
                association.status = STATUS_DIAGNOSTIC
                db.session.add(association)
        run.status = STATUS_STALE
        run.diagnostics = (
            f'{{"stale": true, "expected_version": "{start_version}", '
            f'"actual_version": "{end_version}"}}'
        )
        db.session.add(run)
    else:
        run.rule_count = rule_count
        db.session.add(run)

    db.session.commit()
    app.logger.info(
        "association rules updated for scope %s (%d rules, stale=%s)",
        start_epoch,
        rule_count,
        is_stale,
    )
