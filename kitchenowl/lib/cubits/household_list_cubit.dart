import 'package:equatable/equatable.dart';
import 'package:flutter_bloc/flutter_bloc.dart';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/member.dart';
import 'package:kitchenowl/services/api/api_service.dart';
import 'package:kitchenowl/services/storage/mem_storage.dart';
import 'package:kitchenowl/services/transaction_handler.dart';
import 'package:kitchenowl/services/transactions/household.dart';

class HouseholdListCubit extends Cubit<HouseholdListState> {
  HouseholdListCubit() : super(const LoadingHouseholdListState([])) {
    refresh(true);
    refresh();
    ApiService.getInstance().onHouseholdUpdate(onHouseholdUpdate);
  }

  @override
  Future<void> close() {
    ApiService.getInstance().offHouseholdUpdate(onHouseholdUpdate);
    return super.close();
  }

  /// Reflects household changes (name, feature flags, ...) made by any member
  /// in the household list without waiting for the next manual refresh.
  void onHouseholdUpdate(dynamic data) {
    if (data is! Map<String, dynamic> ||
        !data.containsKey('household') ||
        data['household'] is! Map<String, dynamic>) {
      return;
    }
    final updated = Household.fromJson(
      Map<String, dynamic>.from(data['household']),
    );
    final households = List<Household>.from(state.households);
    final i = households.indexWhere((e) => e.id == updated.id);
    if (i < 0 || isClosed) {
      return;
    }
    households[i] = updated;
    MemStorage.getInstance().writeHouseholds(households);
    emit(HouseholdListState(households));
  }

  Future<void> refresh([bool forceOffline = false]) async {
    List<Household>? households =
        await TransactionHandler.getInstance().runTransaction(
      TransactionHouseholdGetAll(),
      forceOffline: forceOffline,
    );

    if (!isClosed) {
      emit(HouseholdListState(
        households ?? [],
      ));
    }
  }

  Future<void> leaveHousehold(Household household, Member member) async {
    await ApiService.getInstance().removeHouseholdMember(household, member);

    return refresh();
  }
}

class HouseholdListState extends Equatable {
  final List<Household> households;

  const HouseholdListState(
    this.households,
  );

  HouseholdListState copyWith({
    List<Household>? households,
  }) =>
      HouseholdListState(
        households ?? this.households,
      );

  @override
  List<Object?> get props => [households];
}

class LoadingHouseholdListState extends HouseholdListState {
  const LoadingHouseholdListState(super.households);

  @override
  HouseholdListState copyWith({
    List<Household>? households,
  }) =>
      LoadingHouseholdListState(
        households ?? this.households,
      );
}
