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
    [property: JsonPropertyName("uploaded_at")] string UploadedAt);

public sealed record ChatRequest(
    [property: JsonPropertyName("question")] string Question,
    [property: JsonPropertyName("dept_id")] string DeptId = "general",
    [property: JsonPropertyName("top_k")] int TopK = 5);

public sealed record CitationItem(
    [property: JsonPropertyName("doc_id")] string DocId,
    [property: JsonPropertyName("filename")] string Filename,
    [property: JsonPropertyName("dept_id")] string DeptId,
    [property: JsonPropertyName("page_number")] int? PageNumber,
    [property: JsonPropertyName("score")] double Score,
    [property: JsonPropertyName("snippet")] string Snippet);

public sealed record ChatResponse(
    [property: JsonPropertyName("answer")] string Answer,
    [property: JsonPropertyName("citations")] IReadOnlyList<CitationItem> Citations);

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
        CancellationToken cancellationToken = default)
    {
        var path = string.IsNullOrWhiteSpace(deptId)
            ? "api/v1/documents"
            : $"api/v1/documents?dept_id={Uri.EscapeDataString(deptId.Trim())}";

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
