using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace RagDemo.Web.Services;

public sealed record DepartmentInfo(
    string Id,
    string DisplayName,
    string ShortLabel,
    string BadgeCssClass,
    string FilterExpression);

public static class DepartmentCatalog
{
    public static readonly IReadOnlyList<DepartmentInfo> All =
    [
        new(
            Id: "general",
            DisplayName: "公開規章 (general)",
            ShortLabel: "公開規章",
            BadgeCssClass: "bg-secondary-subtle text-secondary-emphasis border border-secondary-subtle",
            FilterExpression: "dept_id == \"general\""),
        new(
            Id: "underwriting",
            DisplayName: "核保部 (underwriting)",
            ShortLabel: "核保部",
            BadgeCssClass: "bg-warning-subtle text-warning-emphasis border border-warning-subtle",
            FilterExpression: "dept_id IN [\"underwriting\", \"general\"]"),
        new(
            Id: "it",
            DisplayName: "資訊部 (it)",
            ShortLabel: "資訊部",
            BadgeCssClass: "bg-info-subtle text-info-emphasis border border-info-subtle",
            FilterExpression: "dept_id IN [\"it\", \"general\"]")
    ];

    public static DepartmentInfo Resolve(string? deptId)
    {
        var key = (deptId ?? "general").Trim().ToLowerInvariant();
        return All.FirstOrDefault(d => d.Id == key)
            ?? new(
                Id: key,
                DisplayName: key,
                ShortLabel: key,
                BadgeCssClass: "bg-light text-dark border",
                FilterExpression: $"dept_id IN [\"{key}\", \"general\"]");
    }
}

public sealed record HealthResponse(
    [property: JsonPropertyName("status")] string Status,
    [property: JsonPropertyName("qdrant_connected")] bool QdrantConnected,
    [property: JsonPropertyName("llm_model")] string LlmModel);

public sealed record IngestResponse(
    [property: JsonPropertyName("doc_id")] string DocId,
    [property: JsonPropertyName("filename")] string Filename,
    [property: JsonPropertyName("dept_id")] string DeptId,
    [property: JsonPropertyName("chunks_count")] int ChunksCount);

public sealed record DocumentItem(
    [property: JsonPropertyName("doc_id")] string DocId,
    [property: JsonPropertyName("filename")] string Filename,
    [property: JsonPropertyName("dept_id")] string DeptId,
    [property: JsonPropertyName("uploaded_at")] string UploadedAt,
    [property: JsonPropertyName("company_uid")] string? CompanyUid = null,
    [property: JsonPropertyName("company_name")] string? CompanyName = null,
    [property: JsonPropertyName("product_code")] string? ProductCode = null,
    [property: JsonPropertyName("product_name")] string? ProductName = null);

public sealed record ChatRequest(
    [property: JsonPropertyName("question")] string Question,
    [property: JsonPropertyName("dept_id")] string DeptId = "general",
    [property: JsonPropertyName("top_k")] int TopK = 5,
    [property: JsonPropertyName("company_uid"), JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? CompanyUid = null);

public sealed record CitationItem(
    [property: JsonPropertyName("doc_id")] string DocId,
    [property: JsonPropertyName("filename")] string Filename,
    [property: JsonPropertyName("dept_id")] string DeptId,
    [property: JsonPropertyName("page_number")] int? PageNumber,
    [property: JsonPropertyName("score")] double Score,
    [property: JsonPropertyName("snippet")] string Snippet,
    [property: JsonPropertyName("company_uid")] string? CompanyUid = null,
    [property: JsonPropertyName("company_name")] string? CompanyName = null,
    [property: JsonPropertyName("product_code")] string? ProductCode = null,
    [property: JsonPropertyName("product_name")] string? ProductName = null);

public sealed record ChatResponse(
    [property: JsonPropertyName("answer")] string Answer,
    [property: JsonPropertyName("citations")] IReadOnlyList<CitationItem> Citations);

public sealed record InsuranceCompanyItem(
    [property: JsonPropertyName("uid")] string Uid,
    [property: JsonPropertyName("name")] string Name,
    [property: JsonPropertyName("company_type")] string CompanyType);

public sealed record InsuranceSyncRequest(
    [property: JsonPropertyName("uid")] string Uid,
    [property: JsonPropertyName("company_type")] string CompanyType = "auto",
    [property: JsonPropertyName("dept_id")] string DeptId = "general",
    [property: JsonPropertyName("mode")] string Mode = "download_and_ingest",
    [property: JsonPropertyName("concurrency")] int Concurrency = 6,
    [property: JsonPropertyName("force_redownload")] bool ForceRedownload = false,
    [property: JsonPropertyName("force_reingest")] bool ForceReingest = false,
    [property: JsonPropertyName("max_pages")] int? MaxPages = null,
    [property: JsonPropertyName("max_products")] int? MaxProducts = null,
    [property: JsonPropertyName("parser_mode")] string ParserMode = "auto");

public sealed record InsuranceSyncJobStatus(
    [property: JsonPropertyName("job_id")] string JobId,
    [property: JsonPropertyName("uid")] string Uid,
    [property: JsonPropertyName("company_name")] string CompanyName,
    [property: JsonPropertyName("company_type")] string CompanyType,
    [property: JsonPropertyName("dept_id")] string DeptId,
    [property: JsonPropertyName("mode")] string Mode,
    [property: JsonPropertyName("status")] string Status,
    [property: JsonPropertyName("phase")] string Phase,
    [property: JsonPropertyName("total_pages")] int TotalPages,
    [property: JsonPropertyName("scanned_pages")] int ScannedPages,
    [property: JsonPropertyName("total_products")] int TotalProducts,
    [property: JsonPropertyName("downloaded_count")] int DownloadedCount,
    [property: JsonPropertyName("already_downloaded_count")] int AlreadyDownloadedCount,
    [property: JsonPropertyName("no_clause_count")] int NoClauseCount,
    [property: JsonPropertyName("download_failed_count")] int DownloadFailedCount,
    [property: JsonPropertyName("ingested_count")] int IngestedCount,
    [property: JsonPropertyName("skipped_ingest_count")] int SkippedIngestCount,
    [property: JsonPropertyName("ingest_failed_count")] int IngestFailedCount,
    [property: JsonPropertyName("total_chunks")] int TotalChunks,
    [property: JsonPropertyName("current_item")] string CurrentItem,
    [property: JsonPropertyName("started_at")] string StartedAt,
    [property: JsonPropertyName("updated_at")] string UpdatedAt,
    [property: JsonPropertyName("finished_at")] string? FinishedAt,
    [property: JsonPropertyName("error_message")] string? ErrorMessage,
    [property: JsonPropertyName("recent_errors")] IReadOnlyList<string> RecentErrors);

public sealed record InsuranceCompanyManifestSummary(
    [property: JsonPropertyName("uid")] string Uid,
    [property: JsonPropertyName("company_name")] string CompanyName,
    [property: JsonPropertyName("company_type")] string CompanyType,
    [property: JsonPropertyName("total_pages")] int TotalPages,
    [property: JsonPropertyName("total_products")] int TotalProducts,
    [property: JsonPropertyName("downloaded_count")] int DownloadedCount,
    [property: JsonPropertyName("no_clause_count")] int NoClauseCount,
    [property: JsonPropertyName("download_failed_count")] int DownloadFailedCount,
    [property: JsonPropertyName("ingested_count")] int IngestedCount,
    [property: JsonPropertyName("ingest_failed_count")] int IngestFailedCount,
    [property: JsonPropertyName("total_chunks")] int TotalChunks,
    [property: JsonPropertyName("updated_at")] string UpdatedAt);

public sealed class RagApiException(HttpStatusCode statusCode, string message, Exception? innerException = null)
    : Exception(message, innerException)
{
    public HttpStatusCode StatusCode { get; } = statusCode;
}

public sealed class RagApiClient(HttpClient httpClient)
{
    private static readonly JsonSerializerOptions JsonOptions = new(JsonSerializerDefaults.Web);

    public async Task<HealthResponse> GetHealthAsync(CancellationToken cancellationToken = default)
    {
        try
        {
            using var response = await httpClient.GetAsync("health", cancellationToken);
            if (!response.IsSuccessStatusCode)
            {
                return new HealthResponse("offline", false, string.Empty);
            }

            var payload = await response.Content.ReadFromJsonAsync<HealthResponse>(JsonOptions, cancellationToken);
            return payload ?? new HealthResponse("offline", false, string.Empty);
        }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException or JsonException)
        {
            return new HealthResponse("offline", false, string.Empty);
        }
    }

    public async Task<IReadOnlyList<DocumentItem>> GetDocumentsAsync(
        string? deptId = null,
        string? companyUid = null,
        CancellationToken cancellationToken = default)
    {
        var query = new List<string>();
        if (!string.IsNullOrWhiteSpace(deptId))
        {
            query.Add($"dept_id={Uri.EscapeDataString(deptId.Trim())}");
        }
        if (!string.IsNullOrWhiteSpace(companyUid))
        {
            query.Add($"company_uid={Uri.EscapeDataString(companyUid.Trim())}");
        }
        var path = query.Count == 0
            ? "api/v1/documents"
            : $"api/v1/documents?{string.Join("&", query)}";

        using var response = await httpClient.GetAsync(path, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<List<DocumentItem>>(JsonOptions, cancellationToken) ?? [];
    }

    public async Task<IngestResponse> IngestDocumentAsync(
        Stream fileStream,
        string fileName,
        string deptId,
        CancellationToken cancellationToken = default)
    {
        using var form = new MultipartFormDataContent();
        using var streamContent = new StreamContent(fileStream);
        streamContent.Headers.ContentType = new MediaTypeHeaderValue(ResolveContentType(fileName));

        form.Add(streamContent, "file", fileName);
        form.Add(new StringContent(string.IsNullOrWhiteSpace(deptId) ? "general" : deptId.Trim()), "dept_id");

        using var response = await httpClient.PostAsync("api/v1/documents/ingest", form, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<IngestResponse>(JsonOptions, cancellationToken)
            ?? throw new RagApiException(response.StatusCode, "後端回傳空白的文件匯入結果。");
    }

    public async Task DeleteDocumentAsync(string docId, CancellationToken cancellationToken = default)
    {
        var path = $"api/v1/documents/{Uri.EscapeDataString(docId)}";
        using var response = await httpClient.DeleteAsync(path, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);
    }

    public async Task<ChatResponse> ChatAsync(ChatRequest request, CancellationToken cancellationToken = default)
    {
        using var response = await httpClient.PostAsJsonAsync("api/v1/chat", request, JsonOptions, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<ChatResponse>(JsonOptions, cancellationToken)
            ?? throw new RagApiException(response.StatusCode, "後端回傳空白的問答結果。");
    }

    public async Task<IReadOnlyList<InsuranceCompanyItem>> GetInsuranceCompaniesAsync(
        CancellationToken cancellationToken = default)
    {
        using var response = await httpClient.GetAsync("api/v1/insurance/companies", cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<List<InsuranceCompanyItem>>(JsonOptions, cancellationToken) ?? [];
    }

    public async Task<InsuranceSyncJobStatus> StartInsuranceSyncAsync(
        InsuranceSyncRequest request,
        CancellationToken cancellationToken = default)
    {
        using var response = await httpClient.PostAsJsonAsync("api/v1/insurance/sync", request, JsonOptions, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<InsuranceSyncJobStatus>(JsonOptions, cancellationToken)
            ?? throw new RagApiException(response.StatusCode, "後端回傳空白的同步任務狀態。");
    }

    public async Task<IReadOnlyList<InsuranceSyncJobStatus>> GetInsuranceJobsAsync(
        CancellationToken cancellationToken = default)
    {
        using var response = await httpClient.GetAsync("api/v1/insurance/jobs", cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<List<InsuranceSyncJobStatus>>(JsonOptions, cancellationToken) ?? [];
    }

    public async Task<InsuranceSyncJobStatus> GetInsuranceJobAsync(
        string jobId,
        CancellationToken cancellationToken = default)
    {
        var path = $"api/v1/insurance/jobs/{Uri.EscapeDataString(jobId)}";
        using var response = await httpClient.GetAsync(path, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<InsuranceSyncJobStatus>(JsonOptions, cancellationToken)
            ?? throw new RagApiException(response.StatusCode, "後端回傳空白的任務狀態。");
    }

    public async Task<InsuranceSyncJobStatus> CancelInsuranceJobAsync(
        string jobId,
        CancellationToken cancellationToken = default)
    {
        var path = $"api/v1/insurance/jobs/{Uri.EscapeDataString(jobId)}/cancel";
        using var response = await httpClient.PostAsync(path, null, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<InsuranceSyncJobStatus>(JsonOptions, cancellationToken)
            ?? throw new RagApiException(response.StatusCode, "後端回傳空白的取消結果。");
    }

    public async Task<InsuranceCompanyManifestSummary> GetInsuranceCompanyStatusAsync(
        string uid,
        CancellationToken cancellationToken = default)
    {
        var path = $"api/v1/insurance/companies/{Uri.EscapeDataString(uid.Trim())}/status";
        using var response = await httpClient.GetAsync(path, cancellationToken);
        await EnsureSuccessAsync(response, cancellationToken);

        return await response.Content.ReadFromJsonAsync<InsuranceCompanyManifestSummary>(JsonOptions, cancellationToken)
            ?? throw new RagApiException(response.StatusCode, "後端回傳空白的統編狀態。");
    }

    private static async Task EnsureSuccessAsync(HttpResponseMessage response, CancellationToken cancellationToken)
    {
        if (response.IsSuccessStatusCode)
        {
            return;
        }

        var detail = await TryExtractErrorDetailAsync(response, cancellationToken);
        throw new RagApiException(
            response.StatusCode,
            string.IsNullOrWhiteSpace(detail)
                ? $"後端服務呼叫失敗（HTTP {(int)response.StatusCode} {response.ReasonPhrase}）。"
                : detail);
    }

    private static async Task<string?> TryExtractErrorDetailAsync(
        HttpResponseMessage response,
        CancellationToken cancellationToken)
    {
        var raw = await response.Content.ReadAsStringAsync(cancellationToken);
        if (string.IsNullOrWhiteSpace(raw))
        {
            return null;
        }

        try
        {
            using var doc = JsonDocument.Parse(raw);
            if (doc.RootElement.TryGetProperty("detail", out var detailProp))
            {
                return detailProp.ValueKind == JsonValueKind.String
                    ? detailProp.GetString()
                    : detailProp.GetRawText();
            }
        }
        catch (JsonException)
        {
            // Fall through to returning raw error body truncated
        }

        return raw.Length > 300 ? raw[..300] : raw;
    }

    private static string ResolveContentType(string fileName)
    {
        return Path.GetExtension(fileName).ToLowerInvariant() switch
        {
            ".pdf" => "application/pdf",
            ".docx" => "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".md" => "text/markdown",
            ".txt" => "text/plain",
            _ => "application/octet-stream"
        };
    }
}
