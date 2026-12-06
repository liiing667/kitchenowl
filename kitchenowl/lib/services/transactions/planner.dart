import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/planner.dart';
import 'package:kitchenowl/models/recipe.dart';
import 'package:kitchenowl/services/api/api_service.dart';
import 'package:kitchenowl/services/storage/mem_storage.dart';
import 'package:kitchenowl/services/transaction.dart';

class TransactionPlannerGetPlannedRecipes
    extends Transaction<List<RecipePlan>> {
  final Household household;

  TransactionPlannerGetPlannedRecipes({
    DateTime? timestamp,
    required this.household,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerGetPlannedRecipes",
        );

  @override
  Future<List<RecipePlan>> runLocal() async {
    final recipes = List<Recipe>.from(
      await MemStorage.getInstance().readRecipes(household) ?? const [],
    );
    recipes.retainWhere((e) => e.isPlanned);

    return recipes
        .expand((r) => r.plannedCookingDates.isNotEmpty
            ? r.plannedCookingDates.map((cookingDate) =>
                RecipePlan(recipe: r, cookingDate: cookingDate))
            : [RecipePlan(recipe: r)])
        .toList();
  }

  @override
  Future<List<RecipePlan>?> runOnline() async {
    return await ApiService.getInstance().getPlanned(household);
  }
}

class TransactionPlannerGetRecentPlannedRecipes
    extends Transaction<List<Recipe>> {
  final Household household;
  final int? page;

  TransactionPlannerGetRecentPlannedRecipes({
    DateTime? timestamp,
    required this.household,
    this.page,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerGetRecentPlannedRecipes",
        );

  @override
  Future<List<Recipe>> runLocal() async {
    return const [];
  }

  @override
  Future<List<Recipe>?> runOnline() async {
    return await ApiService.getInstance()
        .getRecentPlannedRecipes(household, page);
  }
}

class TransactionPlannerGetSuggestedRecipes extends Transaction<List<Recipe>> {
  final Household household;
  final int? page;

  TransactionPlannerGetSuggestedRecipes({
    DateTime? timestamp,
    required this.household,
    this.page,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerGetSuggestedRecipes",
        );

  @override
  Future<List<Recipe>> runLocal() async {
    return const [];
  }

  @override
  Future<List<Recipe>?> runOnline() async {
    return await ApiService.getInstance().getSuggestedRecipes(household, page);
  }
}

class TransactionPlannerAddRecipe extends Transaction<bool> {
  final Household household;
  final RecipePlan recipePlan;

  TransactionPlannerAddRecipe({
    required this.household,
    required this.recipePlan,
    DateTime? timestamp,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerAddRecipe",
        );

  factory TransactionPlannerAddRecipe.fromJson(
    Map<String, dynamic> map,
    DateTime timestamp,
  ) =>
      TransactionPlannerAddRecipe(
        household: Household.fromJson(map['household']),
        recipePlan: RecipePlan.fromJson(map['recipePlan']),
        timestamp: timestamp,
      );

  @override
  bool get saveTransaction => true;

  @override
  Map<String, dynamic> toJson() => super.toJson()
    ..addAll({
      "household": household.toJsonWithId(),
      "recipePlan": recipePlan.toJsonWithId(),
    });

  @override
  Future<bool> runLocal() async {
    return true;
  }

  @override
  Future<bool?> runOnline() {
    return ApiService.getInstance().addPlannedRecipe(household, recipePlan);
  }
}

class TransactionPlannerRemoveRecipe extends Transaction<bool> {
  final Household household;
  final Recipe recipe;
  final DateTime? cookingDate;

  TransactionPlannerRemoveRecipe({
    required this.household,
    required this.recipe,
    this.cookingDate,
    DateTime? timestamp,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerRemoveRecipe",
        );

  factory TransactionPlannerRemoveRecipe.fromJson(
    Map<String, dynamic> map,
    DateTime timestamp,
  ) =>
      TransactionPlannerRemoveRecipe(
        household: Household.fromJson(map['household']),
        recipe: Recipe.fromJson(map['recipe']),
        timestamp: timestamp,
        cookingDate: map['cooking_date'],
      );

  @override
  bool get saveTransaction => true;

  @override
  Map<String, dynamic> toJson() => super.toJson()
    ..addAll({
      "household": household.toJsonWithId(),
      "recipe": recipe.toJsonWithId(),
      "cooking_date": cookingDate?.millisecondsSinceEpoch,
    });

  @override
  Future<bool> runLocal() async {
    return true;
  }

  @override
  Future<bool?> runOnline() {
    return ApiService.getInstance()
        .removePlannedRecipe(household, recipe, cookingDate);
  }
}

class TransactionPlannerReplaceRecipe extends Transaction<Map<String, dynamic>?> {
  final Household household;
  final int oldRecipeId;
  final int newRecipeId;
  final DateTime? cookingDate;
  final int? yields;

  TransactionPlannerReplaceRecipe({
    required this.household,
    required this.oldRecipeId,
    required this.newRecipeId,
    this.cookingDate,
    this.yields,
    DateTime? timestamp,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerReplaceRecipe",
        );

  factory TransactionPlannerReplaceRecipe.fromJson(
    Map<String, dynamic> map,
    DateTime timestamp,
  ) =>
      TransactionPlannerReplaceRecipe(
        household: Household.fromJson(map['household']),
        oldRecipeId: map['old_recipe_id'] as int,
        newRecipeId: map['new_recipe_id'] as int,
        cookingDate: map['cooking_date'] != null
            ? DateTime.fromMillisecondsSinceEpoch(map['cooking_date'] as int)
            : null,
        yields: map['yields'] as int?,
        timestamp: timestamp,
      );

  @override
  bool get saveTransaction => true;

  @override
  Map<String, dynamic> toJson() => super.toJson()
    ..addAll({
      "household": household.toJsonWithId(),
      "old_recipe_id": oldRecipeId,
      "new_recipe_id": newRecipeId,
      "cooking_date": cookingDate?.millisecondsSinceEpoch,
      "yields": yields,
    });

  @override
  Future<Map<String, dynamic>?> runLocal() async {
    // The replace is an online authoritative operation; offline replay is
    // handled by the transaction queue like the other planner mutations.
    return null;
  }

  @override
  Future<Map<String, dynamic>?> runOnline() {
    return ApiService.getInstance().replacePlannedRecipe(
      household,
      oldRecipeId: oldRecipeId,
      newRecipeId: newRecipeId,
      cookingDate: cookingDate,
      yields: yields,
    );
  }
}

class TransactionPlannerRefreshSuggestedRecipes
    extends Transaction<List<Recipe>> {
  final Household household;

  TransactionPlannerRefreshSuggestedRecipes({
    DateTime? timestamp,
    required this.household,
  }) : super.internal(
          timestamp ?? DateTime.now(),
          "TransactionPlannerRefreshSuggestedRecipes",
        );

  @override
  Future<List<Recipe>> runLocal() async {
    return const [];
  }

  @override
  Future<List<Recipe>?> runOnline() async {
    return await ApiService.getInstance().refreshSuggestedRecipes(household);
  }
}
