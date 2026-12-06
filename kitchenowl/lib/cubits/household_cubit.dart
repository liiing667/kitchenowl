import 'package:equatable/equatable.dart';
import 'package:flutter_bloc/flutter_bloc.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/services/api/api_service.dart';
import 'package:kitchenowl/services/storage/mem_storage.dart';
import 'package:kitchenowl/services/transaction_handler.dart';
import 'package:kitchenowl/services/transactions/household.dart';

class HouseholdCubit extends Cubit<HouseholdState> {
  HouseholdCubit(Household household)
      : super(HouseholdState(
          household: household,
        )) {
    refresh();
    ApiService.getInstance().onHouseholdUpdate(onHouseholdUpdate);
  }

  @override
  Future<void> close() {
    ApiService.getInstance().offHouseholdUpdate(onHouseholdUpdate);
    return super.close();
  }

  /// Handles the `household:update` socket event emitted whenever the
  /// household (e.g. a feature flag, the name or the view ordering) changes
  /// on the backend, including changes made on another device.
  void onHouseholdUpdate(dynamic data) {
    if (data is! Map<String, dynamic> ||
        !data.containsKey('household') ||
        data['household'] is! Map<String, dynamic>) {
      return;
    }
    final household = Household.fromJson(
      Map<String, dynamic>.from(data['household']),
    );
    if (household.id != state.household.id || isClosed) {
      return;
    }
    _updateCachedHousehold(household);
    emit(state.copyWith(household: household));
  }

  Future<void> refresh() async {
    final household = await TransactionHandler.getInstance().runTransaction(
      TransactionHouseholdGet(
        household: state.household,
      ),
    );
    if (household == null) {
      emit(NotFoundHouseholdState(household: state.household));
    } else {
      emit(state.copyWith(household: household));
    }
  }

  /// Keeps the shared in-memory household cache in sync so that offline
  /// transactions and other cubits never read stale feature flags or names.
  Future<void> _updateCachedHousehold(Household household) async {
    final households = await MemStorage.getInstance().readHouseholds() ?? [];
    final i = households.indexWhere((e) => e.id == household.id);
    if (i >= 0) {
      households[i] = household;
    } else {
      households.add(household);
    }
    await MemStorage.getInstance().writeHouseholds(households);
  }
}

class HouseholdState extends Equatable {
  final Household household;

  const HouseholdState({
    required this.household,
  });

  HouseholdState copyWith({
    Household? household,
  }) =>
      HouseholdState(
        household: household ?? this.household,
      );

  @override
  List<Object?> get props => [household];
}

class NotFoundHouseholdState extends HouseholdState {
  const NotFoundHouseholdState({required super.household});
}
