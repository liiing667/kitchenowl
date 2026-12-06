import 'dart:convert';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/planner.dart';
import 'package:kitchenowl/models/recipe.dart';
import 'package:kitchenowl/services/api/api_service.dart';

extension PlannerApi on ApiService {
  static const baseRoute = '/planner';

  Future<List<RecipePlan>?> getPlanned(Household household) async {
    final res = await get('${householdPath(household)}$baseRoute');
    if (res.statusCode != 200) return null;

    final body = List.from(jsonDecode(res.body));

    return body.map((e) => RecipePlan.fromJson(e)).toList();
  }

  Future<bool> addPlannedRecipe(
    Household household,
    RecipePlan recipePlan,
  ) async {
    final res = await post(
      '${householdPath(household)}$baseRoute/recipe',
      jsonEncode(recipePlan.toJson()),
    );

    return res.statusCode == 200;
  }

  Future<bool> removePlannedRecipe(
    Household household,
    Recipe recipe,
    DateTime? cookingDate,
  ) async {
    final body = {};
    if (cookingDate != null)
      body['cooking_date'] = cookingDate.millisecondsSinceEpoch;
    final res = await delete(
      '${householdPath(household)}$baseRoute/recipe/${recipe.id}',
      body: jsonEncode(body),
    );

    return res.statusCode == 200;
  }

  /// Atomically replace the plan reference at [cookingDate] from
  /// [oldRecipeId] to [newRecipeId].  The date slot keeps its identity while
  /// the recipe reference is swapped in one server transaction, so the old
  /// recipe's quantities are not left attached to the same date.  User
  /// manually added shopping items are unaffected.
  Future<Map<String, dynamic>?> replacePlannedRecipe(
    Household household, {
    required int oldRecipeId,
    required int newRecipeId,
    DateTime? cookingDate,
    int? yields,
  }) async {
    final body = <String, dynamic>{
      'old_recipe_id': oldRecipeId,
      'new_recipe_id': newRecipeId,
    };
    if (cookingDate != null) {
      body['cooking_date'] = cookingDate.millisecondsSinceEpoch;
    }
    if (yields != null) body['yields'] = yields;
    final res = await post(
      '${householdPath(household)}$baseRoute/replace',
      jsonEncode(body),
    );
    if (res.statusCode != 200) return null;
    return jsonDecode(res.body) as Map<String, dynamic>;
  }

  Future<List<Recipe>?> getRecentPlannedRecipes(
    Household household,
    int? page,
  ) async {
    final res = await get(
        '${householdPath(household)}$baseRoute/recent-recipes' +
            (page == null ? '' : '/${page}'));
    if (res.statusCode != 200) return null;

    final body = List.from(jsonDecode(res.body));

    return body.map((e) => Recipe.fromJson(e)).toList();
  }

  Future<List<Recipe>?> getSuggestedRecipes(
    Household household,
    int? page,
  ) async {
    final res = await get(
        '${householdPath(household)}$baseRoute/suggested-recipes' +
            (page == null ? '' : '/${page}'));
    if (res.statusCode != 200) return null;

    final body = List.from(jsonDecode(res.body));

    return body.map((e) => Recipe.fromJson(e)).toList();
  }

  Future<List<Recipe>?> refreshSuggestedRecipes(Household household) async {
    final res = await get(
      '${householdPath(household)}$baseRoute/refresh-suggested-recipes',
    );
    if (res.statusCode != 200) return null;

    final body = List.from(jsonDecode(res.body));

    return body.map((e) => Recipe.fromJson(e)).toList();
  }
}
