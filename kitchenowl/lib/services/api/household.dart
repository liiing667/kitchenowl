import 'dart:convert';
import 'package:kitchenowl/models/household.dart';
import 'package:kitchenowl/models/member.dart';
import 'package:kitchenowl/models/user.dart';
import 'package:kitchenowl/services/api/api_service.dart';

extension HouseholdApi on ApiService {
  static const baseRoute = '/household';

  Future<List<Household>?> getAllHouseholds() async {
    final res = await get(baseRoute);
    if (res.statusCode != 200) return null;

    final body = List.from(jsonDecode(res.body));

    return body.map((e) => Household.fromJson(e)).toList();
  }

  Future<({Household? household, int statusCode})> getHousehold(
      Household household) async {
    final res = await get("$baseRoute/${household.id}");
    if (res.statusCode != 200)
      return (household: null, statusCode: res.statusCode);

    return (
      household: Household.fromJson(jsonDecode(res.body)),
      statusCode: 200,
    );
  }

  /// Updates the household and returns the server-authoritative household.
  ///
  /// Returning the updated object (instead of just a success flag) allows the
  /// caller to replace potentially stale local state with the current server
  /// version, preventing an outdated cached name/feature flag from overwriting
  /// changes made by another member (last-write-wins on stale objects).
  Future<Household?> updateHousehold(Household household) async {
    final res = await post(
      '$baseRoute/${household.id}',
      jsonEncode(household.toJson()),
    );

    if (res.statusCode != 200) return null;

    return Household.fromJson(jsonDecode(res.body));
  }

  Future<Household?> addHousehold(Household household) async {
    final res = await post(
      baseRoute,
      jsonEncode(household.toJson()
        ..addAll({
          if (household.member != null)
            "member": household.member!.map((e) => e.id).toList(),
        })),
    );

    if (res.statusCode != 200) return null;

    return Household.fromJson(jsonDecode(res.body));
  }

  Future<bool> deleteHousehold(Household household) async {
    final res = await delete('$baseRoute/${household.id}');

    return res.statusCode == 200;
  }

  Future<bool> removeHouseholdMember(
    Household household,
    User user,
  ) async {
    final res = await delete('$baseRoute/${household.id}/member/${user.id}');

    return res.statusCode == 200;
  }

  Future<bool> putHouseholdMember(
    Household household,
    Member member,
  ) async {
    final res = await put(
      '$baseRoute/${household.id}/member/${member.id}',
      jsonEncode(member.toJson()),
    );

    return res.statusCode == 200;
  }

  void onHouseholdUpdate(dynamic Function(dynamic) handler) {
    socket.on("household:update", handler);
  }

  void offHouseholdUpdate(dynamic Function(dynamic) handler) {
    socket.off("household:update", handler);
  }
}
