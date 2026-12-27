import 'dart:convert';

import '../config/app_config.dart';
import '../models/feedback_model.dart';
import '../models/management_models.dart';
import 'api_client.dart';
import 'auth_service.dart';

class ManagementService {
  ManagementService(this._authService);

  final AuthService _authService;
  AuthService get authService => _authService;

  Uri _analyticsUri(Map<String,String> filters) =>
      Uri.parse('${AppConfig.baseUrl}/api/mobile/analytics/').replace(queryParameters:filters);

  Future<Map<String,dynamic>> analytics(Map<String,String> filters, {Map<String,dynamic>? settings}) async {
    final uri=_analyticsUri(filters);
    final response=settings==null
      ? await _authService.apiClient.get(uri,headers:_authService.authHeaders())
      : await _authService.apiClient.post(uri,headers:{..._authService.authHeaders(),'Content-Type':'application/json'},body:jsonEncode(settings));
    final data=ApiClient.safeJsonDecode(utf8.decode(response.bodyBytes));
    if(response.statusCode!=200 || data.isEmpty) throw Exception(data['error']??'Analytics unavailable');
    return data;
  }

  Future<List<int>> exportAnalytics(Map<String,String> filters,String type) async {
    final response=await _authService.apiClient.get(_analyticsUri({...filters,'format':type}),headers:_authService.authHeaders());
    if(response.statusCode!=200 || !(response.headers['content-type']??'').startsWith('application/')) throw Exception('Export unavailable');
    return response.bodyBytes;
  }

  Future<ProductListResponse> fetchProducts({String query = ''}) async {
    final queryPart = query.trim().isEmpty ? '' : '?q=${Uri.encodeQueryComponent(query.trim())}';
    final response = await _authService.apiClient.get(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/products/$queryPart'),
      headers: _authService.authHeaders(),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    final productsRaw = body['products'];
    final products = productsRaw is List
        ? productsRaw.whereType<Map<String, dynamic>>().map(ProductRecord.fromJson).toList(growable: false)
        : <ProductRecord>[];
    return ProductListResponse(
      canEdit: (body['can_edit'] ?? false) == true,
      products: products,
    );
  }

  Future<String> createProduct({
    required String name,
    required String sku,
    required String category,
    required String brand,
    required String unitPrice,
    required String costPrice,
    required int stockQuantity,
    required String description,
    required bool isActive,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/products/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({
        'name': name,
        'sku': sku,
        'category': category,
        'brand': brand,
        'unit_price': unitPrice,
        'cost_price': costPrice,
        'stock_quantity': stockQuantity,
        'description': description,
        'is_active': isActive,
      }),
    );
    final body = ApiClient.safeJsonDecode(response.body);
    return (body['message'] ?? 'Product created.').toString();
  }

  Future<String> updateProduct({
    required int productId,
    required String name,
    required String sku,
    required String category,
    required String brand,
    required String unitPrice,
    required String costPrice,
    required int stockQuantity,
    required String description,
    required bool isActive,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/products/$productId/update/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({
        'name': name,
        'sku': sku,
        'category': category,
        'brand': brand,
        'unit_price': unitPrice,
        'cost_price': costPrice,
        'stock_quantity': stockQuantity,
        'description': description,
        'is_active': isActive,
      }),
    );
    final body = ApiClient.safeJsonDecode(response.body);
    return (body['message'] ?? 'Product updated.').toString();
  }

  Future<ClientListResponse> fetchClients({String query = ''}) async {
    final queryPart = query.trim().isEmpty ? '' : '?q=${Uri.encodeQueryComponent(query.trim())}';
    final response = await _authService.apiClient.get(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/clients/$queryPart'),
      headers: _authService.authHeaders(),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    final clientsRaw = body['clients'];
    final clients = clientsRaw is List
        ? clientsRaw.whereType<Map<String, dynamic>>().map(ClientRecord.fromJson).toList(growable: false)
        : <ClientRecord>[];
    return ClientListResponse(
      canEdit: (body['can_edit'] ?? false) == true,
      clients: clients,
    );
  }

  Future<String> createClient({
    required String name,
    required String phone,
    required String email,
    required String companyName,
    required String address,
    required String notes,
    required bool isActive,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/clients/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({
        'name': name,
        'phone': phone,
        'email': email,
        'company_name': companyName,
        'address': address,
        'notes': notes,
        'is_active': isActive,
      }),
    );
    final body = ApiClient.safeJsonDecode(response.body);
    return (body['message'] ?? 'Client created.').toString();
  }

  Future<String> updateClient({
    required int clientId,
    required String name,
    required String phone,
    required String email,
    required String companyName,
    required String address,
    required String notes,
    required bool isActive,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/clients/$clientId/update/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({
        'name': name,
        'phone': phone,
        'email': email,
        'company_name': companyName,
        'address': address,
        'notes': notes,
        'is_active': isActive,
      }),
    );
    final body = ApiClient.safeJsonDecode(response.body);
    return (body['message'] ?? 'Client updated.').toString();
  }

  Future<PendingApprovalsResponse> fetchPendingApprovals() async {
    final response = await _authService.apiClient.get(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/approvals/pending/'),
      headers: _authService.authHeaders(),
    );
    final body = ApiClient.safeJsonDecode(response.body);

    final approvalsRaw = body['approvals'];
    final approvals = approvalsRaw is List
        ? approvalsRaw
              .whereType<Map<String, dynamic>>()
              .map(PendingApprovalItem.fromJson)
              .toList(growable: false)
        : <PendingApprovalItem>[];
    return PendingApprovalsResponse(
      canAct: (body['can_act'] ?? false) == true,
      approvals: approvals,
    );
  }

  Future<String> respondPendingApproval({
    required int assignmentId,
    required String action,
    String note = '',
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/approvals/pending/$assignmentId/action/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({'action': action, 'note': note}),
    );
    final body = ApiClient.safeJsonDecode(response.body);
    return (body['message'] ?? 'Response submitted.').toString();
  }

  Future<ReportsSummary> fetchReportsSummary({String preset = 'this_month'}) async {
    final response = await _authService.apiClient.get(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/reports/summary/?preset=${Uri.encodeQueryComponent(preset)}'),
      headers: _authService.authHeaders(),
    );
    final body = ApiClient.safeJsonDecode(response.body);
    return ReportsSummary.fromJson(body);
  }

  Future<TechnicianFeedbackResponse> fetchTechnicianFeedback({
    String rating = 'all',
    String query = '',
  }) async {
    final queryParams = <String, String>{};
    if (rating.isNotEmpty && rating != 'all') {
      queryParams['rating'] = rating;
    }
    if (query.trim().isNotEmpty) {
      queryParams['q'] = query.trim();
    }
    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/technician/feedback/')
        .replace(queryParameters: queryParams.isNotEmpty ? queryParams : null);

    final response = await _authService.apiClient.get(
      uri,
      headers: _authService.authHeaders(),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    return TechnicianFeedbackResponse.fromJson(body);
  }
}
