import 'dart:convert';

import '../config/app_config.dart';
import '../models/job_detail.dart';
import '../models/job_item.dart';
import 'api_client.dart';
import 'auth_service.dart';

class JobsSummary {
  const JobsSummary({
    this.count = 0,
    this.partsTotal = '0.00',
    this.serviceTotal = '0.00',
    this.grandTotal = '0.00',
  });

  final int count;
  final String partsTotal;
  final String serviceTotal;
  final String grandTotal;

  factory JobsSummary.fromJson(Map<String, dynamic> json) {
    return JobsSummary(
      count: (json['count'] is num)
          ? (json['count'] as num).toInt()
          : int.tryParse((json['count'] ?? '').toString()) ?? 0,
      partsTotal: (json['parts_total'] ?? '0.00').toString(),
      serviceTotal: (json['service_total'] ?? '0.00').toString(),
      grandTotal: (json['grand_total'] ?? '0.00').toString(),
    );
  }
}

class JobsResponse {
  const JobsResponse({
    required this.jobs,
    required this.summary,
  });

  final List<JobItem> jobs;
  final JobsSummary summary;
}

class JobsService {
  JobsService(this._authService);

  final AuthService _authService;
  AuthService get authService => _authService;

  final Map<String, JobsResponse> _jobsCache = {};
  final Map<String, JobDetail> _jobDetailCache = {};

  String _buildJobsCacheKey({
    String? preset,
    String? reportMonth,
    String? scope,
    int limit = 300,
  }) {
    return '${scope ?? 'all'}_${preset ?? 'all'}_${reportMonth ?? ''}_$limit';
  }

  JobsResponse? getCachedJobsWithSummary({
    String? preset,
    String? reportMonth,
    String? scope,
    int limit = 300,
  }) {
    final key = _buildJobsCacheKey(
      preset: preset,
      reportMonth: reportMonth,
      scope: scope,
      limit: limit,
    );
    return _jobsCache[key];
  }

  List<JobItem>? getCachedJobs({
    String? preset,
    String? reportMonth,
    String? scope,
    int limit = 300,
  }) {
    return getCachedJobsWithSummary(
      preset: preset,
      reportMonth: reportMonth,
      scope: scope,
      limit: limit,
    )?.jobs;
  }

  JobDetail? getCachedJobDetail(String jobCode) {
    return _jobDetailCache[jobCode];
  }

  void setCachedJobDetail(JobDetail detail) {
    _jobDetailCache[detail.jobCode] = detail;
  }

  void invalidateJobsCache() {
    _jobsCache.clear();
  }

  Future<List<JobItem>> fetchJobs({
    String? preset,
    String? reportMonth,
    String? scope,
    int limit = 300,
  }) async {
    final res = await fetchJobsWithSummary(
      preset: preset,
      reportMonth: reportMonth,
      scope: scope,
      limit: limit,
    );
    return res.jobs;
  }

  Future<JobsResponse> fetchJobsWithSummary({
    String? preset,
    String? reportMonth,
    String? scope,
    int limit = 300,
  }) async {
    final queryParams = <String, String>{};
    if (preset != null && preset.trim().isNotEmpty) {
      queryParams['preset'] = preset.trim();
    }
    if (reportMonth != null && reportMonth.trim().isNotEmpty) {
      queryParams['report_month'] = reportMonth.trim();
    }
    if (scope != null && scope.trim().isNotEmpty) {
      queryParams['scope'] = scope.trim();
    }
    queryParams['limit'] = limit.toString();

    final uri = Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/')
        .replace(queryParameters: queryParams.isEmpty ? null : queryParams);

    final response = await _authService.apiClient.get(
      uri,
      headers: _authService.authHeaders(),
    );

    final body = ApiClient.safeJsonDecode(response.body);

    final jobsJson = body['jobs'];
    final jobs = jobsJson is List
        ? jobsJson
            .whereType<Map<String, dynamic>>()
            .map(JobItem.fromJson)
            .toList(growable: false)
        : <JobItem>[];

    final summaryJson = body['summary'];
    final summary = summaryJson is Map<String, dynamic>
        ? JobsSummary.fromJson(summaryJson)
        : JobsSummary(count: jobs.length);

    final result = JobsResponse(jobs: jobs, summary: summary);
    final key = _buildJobsCacheKey(
      preset: preset,
      reportMonth: reportMonth,
      scope: scope,
      limit: limit,
    );
    _jobsCache[key] = result;
    return result;
  }

  Future<JobDetail> fetchJobDetail(String jobCode) async {
    final response = await _authService.apiClient.get(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/'),
      headers: _authService.authHeaders(),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    final detail = JobDetail.fromJson(body);
    _jobDetailCache[jobCode] = detail;
    return detail;
  }

  Future<String> performJobAction({
    required String jobCode,
    required String action,
    Map<String, dynamic>? answers,
  }) async {
    final payload = <String, dynamic>{'action': action};
    if (answers != null) {
      payload['answers'] = answers;
    }
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/action/'),
      headers: _authService.authHeaders(),
      body: jsonEncode(payload),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Action completed.').toString();
  }

  Future<String> updateJobTechnician({
    required String jobCode,
    String? status,
    String? technicianNotes,
    Map<String, dynamic>? answers,
    Map<String, dynamic>? checklistAnswers,
  }) async {
    final payload = <String, dynamic>{};
    if (status != null && status.isNotEmpty) {
      payload['status'] = status;
    }
    if (technicianNotes != null) {
      payload['technician_notes'] = technicianNotes;
    }
    final finalAnswers = answers ?? checklistAnswers;
    if (finalAnswers != null) {
      payload['answers'] = finalAnswers;
      payload['checklist_answers'] = finalAnswers;
    }

    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/technician-update/'),
      headers: _authService.authHeaders(),
      body: jsonEncode(payload),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Job updated successfully.').toString();
  }

  Future<String> requestSpecializedService({
    required String jobCode,
  }) async {
    return performJobAction(
      jobCode: jobCode,
      action: 'request_specialized_service',
    );
  }

  Future<String> returnJobToStaff({
    required String jobCode,
  }) async {
    return performJobAction(
      jobCode: jobCode,
      action: 'return_to_staff',
    );
  }

  Future<String> updateJobRack({
    required String jobCode,
    int? rackId,
    int? rackColumn,
  }) async {
    final payload = <String, dynamic>{
      'rack_id': rackId,
      'rack_column': rackColumn,
    };
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/rack/'),
      headers: _authService.authHeaders(),
      body: jsonEncode(payload),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Rack updated successfully.').toString();
  }

  Future<String> updateJobNotes({
    required String jobCode,
    required String technicianNotes,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/notes/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({'technician_notes': technicianNotes}),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Notes saved.').toString();
  }

  Future<String> addServiceLine({
    required String jobCode,
    required String description,
    required String partCost,
    required String serviceCharge,
    String salesInvoiceNumber = '',
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/service-lines/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({
        'description': description,
        'part_cost': partCost,
        'service_charge': serviceCharge,
        'sales_invoice_number': salesInvoiceNumber,
      }),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Service line added.').toString();
  }

  Future<String> updateServiceLine({
    required String jobCode,
    required int lineId,
    required String description,
    required String partCost,
    required String serviceCharge,
    String salesInvoiceNumber = '',
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse(
        '${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/service-lines/$lineId/update/',
      ),
      headers: _authService.authHeaders(),
      body: jsonEncode({
        'description': description,
        'part_cost': partCost,
        'service_charge': serviceCharge,
        'sales_invoice_number': salesInvoiceNumber,
      }),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Service line updated.').toString();
  }

  Future<String> deleteServiceLine({
    required String jobCode,
    required int lineId,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse(
        '${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/service-lines/$lineId/delete/',
      ),
      headers: _authService.authHeaders(),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Service line deleted.').toString();
  }

  Future<String> saveJobChecklist({
    required String jobCode,
    required Map<String, dynamic> answers,
  }) async {
    final response = await _authService.apiClient.post(
      Uri.parse('${AppConfig.baseUrl}/api/mobile/jobs/$jobCode/checklist/'),
      headers: _authService.authHeaders(),
      body: jsonEncode({'answers': answers}),
    );

    final body = ApiClient.safeJsonDecode(response.body);
    invalidateJobsCache();
    _jobDetailCache.remove(jobCode);
    return (body['message'] ?? 'Checklist saved successfully.').toString();
  }
}
