import 'package:equatable/equatable.dart';
import 'package:flutter_bloc/flutter_bloc.dart';
import 'package:fraction/fraction.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/item.dart';
import 'package:kitchenowl/models/recipe.dart';
import 'package:kitchenowl/models/recipe_scrape.dart';
import 'package:kitchenowl/services/api/api_service.dart';

class RecipeScraperCubit extends Cubit<RecipeScraperState> {
  final String url;
  final Household household;
  int? draftId;
  String? requestId;
  String? rootRequestId;

  RecipeScraperCubit(this.household, this.url)
      : super(const RecipeScraperLoadingState()) {
    scrapeRecipe();
  }

  Future<void> scrapeRecipe() async {
    emit(const RecipeScraperLoadingState());
    await for (final event
        in ApiService.getInstance().scrapeRecipeStream(
      household,
      url,
      draftId: draftId,
      parentRequestId: requestId,
    )) {
      if (isClosed) return;
      switch (event) {
        case RecipeScrapeStatusEvent(:final status):
          emit(RecipeScraperLoadingState(status: status));
        case RecipeScrapeDoneEvent(:final scrape):
          draftId = scrape.draftId ?? draftId;
          requestId = scrape.requestId ?? requestId;
          rootRequestId = scrape.rootRequestId ?? rootRequestId;
          emit(RecipeScraperLoadedState.fromScrape(scrape));
        case RecipeScrapeErrorEvent(statusCode: 400):
          draftId = event.draftId ?? draftId;
          requestId = event.requestId ?? requestId;
          emit(RecipeScraperUnsupportedState());
        case RecipeScrapeErrorEvent(statusCode: 403):
          draftId = event.draftId ?? draftId;
          requestId = event.requestId ?? requestId;
          emit(RecipeScraperForbiddenState());
        case RecipeScrapeErrorEvent():
          draftId = event.draftId ?? draftId;
          requestId = event.requestId ?? requestId;
          emit(RecipeScraperErrorState());
      }
    }
  }

  Future<void> persistDraftEdits() async {
    final state = this.state;
    if (draftId == null || state is! RecipeScraperLoadedState) return;
    final recipe = getRecipe();
    if (recipe == null) return;
    final items = state.items.map(
      (key, value) => MapEntry(key, value?.toJsonWithId()),
    );
    await ApiService.getInstance().updateScrapeDraft(
      household,
      draftId!,
      {
        'recipe': recipe.toJsonWithId(),
        'items': items,
        'edited_item_keys': state.items.keys.toList(),
      },
    );
  }

  void updateItem(String key, RecipeItem? item) {
    final _state = state;
    if (_state is RecipeScraperLoadedState) {
      final map = Map.of(_state.items);
      map[key] = item;
      emit(_state.copyWith(items: map));
    }
  }

  bool hasValidRecipe() {
    return state is RecipeScraperLoadedState &&
        (state as RecipeScraperLoadedState).isValid();
  }

  Recipe? getRecipe() {
    if (!hasValidRecipe()) return null;
    final items = (state as RecipeScraperLoadedState)
        .items
        .values
        .where((e) => e != null)
        .cast<RecipeItem>()
        .fold<List<RecipeItem>>(
      [],
      (l, e) => l.map((o) => o.name).contains(e.name) ? l : l + [e],
    ).toList();

    return (state as RecipeScraperLoadedState).recipe.copyWith(
          items: items,
        );
  }
}

abstract class RecipeScraperState extends Equatable {
  const RecipeScraperState();

  @override
  List<Object?> get props => [];
}

class RecipeScraperLoadingState extends RecipeScraperState {
  final RecipeScrapeStatus? status;

  const RecipeScraperLoadingState({this.status});

  @override
  List<Object?> get props => [status];
}

class RecipeScraperErrorState extends RecipeScraperState {}

class RecipeScraperForbiddenState extends RecipeScraperState {}

class RecipeScraperUnsupportedState extends RecipeScraperState {}

class RecipeScraperLoadedState extends RecipeScraperState {
  final Recipe recipe;
  final Map<String, RecipeItem?> items;

  const RecipeScraperLoadedState({
    required this.recipe,
    required this.items,
  });

  RecipeScraperLoadedState.fromScrape(RecipeScrape scrape)
      : recipe = scrape.recipe,
        items = scrape.items.map(
          (key, value) => MapEntry(
            key,
            value?.withFactor(
              1.toFraction(),
              addDescriptionWhenEmpty: false,
            ),
          ),
        );

  RecipeScraperLoadedState copyWith({
    Recipe? recipe,
    Map<String, RecipeItem?>? items,
  }) =>
      RecipeScraperLoadedState(
        recipe: recipe ?? this.recipe,
        items: items ?? this.items,
      );

  bool isValid() => true;

  @override
  List<Object?> get props => [recipe, items];
}
