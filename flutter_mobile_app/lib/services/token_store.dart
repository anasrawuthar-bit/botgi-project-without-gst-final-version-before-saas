import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'dart:convert';
import 'package:shared_preferences/shared_preferences.dart';

class TokenStore {
  static const _secure = FlutterSecureStorage();
  static const String _tokenKey = 'jwt_access_token';
  static const String _userKey = 'cached_user_profile_json';
  static const String _keepSignedInKey = 'keep_signed_in';

  Future<void> saveToken(String token) async {
    final prefs = await SharedPreferences.getInstance();
    await _secure.write(key: _tokenKey, value: token);
    await prefs.remove(_tokenKey);
  }

  Future<String?> readToken() async {
    final prefs = await SharedPreferences.getInstance();
    final token = await _secure.read(key: _tokenKey);
    if (token != null) return token;
    final legacy = prefs.getString(_tokenKey);
    if (legacy != null) await saveToken(legacy);
    return legacy;
  }

  Future<void> clearToken() async {
    await _secure.delete(key: _tokenKey);
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_tokenKey);
  }

  Future<void> saveUser(Map<String, dynamic> user) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_userKey, jsonEncode(user));
  }

  Future<Map<String, dynamic>?> readUser() async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getString(_userKey);
    if (raw == null || raw.isEmpty) return null;
    try {
      final decoded = jsonDecode(raw);
      if (decoded is Map<String, dynamic>) {
        return decoded;
      }
      if (decoded is Map) {
        return decoded.map((k, v) => MapEntry(k.toString(), v));
      }
    } catch (_) {}
    return null;
  }

  Future<void> clearUser() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.remove(_userKey);
  }

  Future<void> setKeepSignedIn(bool keepSignedIn) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(_keepSignedInKey, keepSignedIn);
  }

  Future<bool> getKeepSignedIn() async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getBool(_keepSignedInKey) ?? true;
  }
}
