using System.Net;
using System.Text;
using System.Text.Json;
using RagDemo.Web.Services;

namespace RagDemo.Web.Tests;

public sealed class RagApiClientTests
{
    private sealed class StubHttpMessageHandler(Func<HttpRequestMessage, CancellationToken, Task<HttpResponseMessage>> handler)
        : HttpMessageHandler
    {
        public HttpRequestMessage? LastRequest { get; private set; }
        public string? LastRequestBody { get; private set; }

        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            LastRequest = request;
            if (request.Content is not null && request.Content is not MultipartFormDataContent)
            {
                LastRequestBody = await request.Content.ReadAsStringAsync(cancellationToken);
            }
            return await handler(request, cancellationToken);
        }
    }

    private static RagApiClient CreateClient(StubHttpMessageHandler handler)
    {
        var httpClient = new HttpClient(handler)
        {
            BaseAddress = new Uri("http://rag-service:8000/")
        };
        return new RagApiClient(httpClient);
    }

    [Fact]
    public async Task GetHealthAsync_ParsesHealthyResponse()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent(
                    """{"status":"ok","qdrant_connected":true,"llm_model":"gemma3:12b"}""",
                    Encoding.UTF8,
                    "application/json")
            }));

        var client = CreateClient(handler);
        var health = await client.GetHealthAsync();

        Assert.Equal("/health", handler.LastRequest?.RequestUri?.AbsolutePath);
        Assert.Equal("ok", health.Status);
        Assert.True(health.QdrantConnected);
        Assert.Equal("gemma3:12b", health.LlmModel);
    }

    [Fact]
    public async Task GetHealthAsync_ReturnsOfflineFallbackOnConnectionError()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            throw new HttpRequestException("Connection refused"));

        var client = CreateClient(handler);
        var health = await client.GetHealthAsync();

        Assert.Equal("offline", health.Status);
        Assert.False(health.QdrantConnected);
        Assert.Equal(string.Empty, health.LlmModel);
    }

    [Fact]
    public async Task GetDocumentsAsync_WithDeptId_SendsQueryParameter()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent(
                    """[{"doc_id":"d1","filename":"uw.docx","dept_id":"underwriting","uploaded_at":"2026-12-28T03:00:00+00:00"}]""",
                    Encoding.UTF8,
                    "application/json")
            }));

        var client = CreateClient(handler);
        var docs = await client.GetDocumentsAsync("underwriting");

        Assert.Equal("/api/v1/documents", handler.LastRequest?.RequestUri?.AbsolutePath);
        Assert.Equal("?dept_id=underwriting", handler.LastRequest?.RequestUri?.Query);
        var doc = Assert.Single(docs);
        Assert.Equal("d1", doc.DocId);
        Assert.Equal("uw.docx", doc.Filename);
        Assert.Equal("underwriting", doc.DeptId);
    }

    [Fact]
    public async Task IngestDocumentAsync_SendsMultipartFormAndParsesResponse()
    {
        string? capturedContentType = null;
        string? capturedBody = null;

        var handler = new StubHttpMessageHandler(async (req, ct) =>
        {
            capturedContentType = req.Content?.Headers.ContentType?.MediaType;
            capturedBody = req.Content is null ? null : await req.Content.ReadAsStringAsync(ct);
            return new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent(
                    """{"doc_id":"uuid-123","filename":"policy.md","dept_id":"it","chunks_count":4}""",
                    Encoding.UTF8,
                    "application/json")
            };
        });

        var client = CreateClient(handler);
        await using var stream = new MemoryStream(Encoding.UTF8.GetBytes("# Hello"));
        var result = await client.IngestDocumentAsync(stream, "policy.md", "it");

        Assert.Equal(HttpMethod.Post, handler.LastRequest?.Method);
        Assert.Equal("/api/v1/documents/ingest", handler.LastRequest?.RequestUri?.AbsolutePath);
        Assert.Equal("multipart/form-data", capturedContentType);
        Assert.NotNull(capturedBody);
        Assert.Contains("policy.md", capturedBody);
        Assert.Contains("dept_id", capturedBody);
        Assert.Contains("it", capturedBody);
        Assert.Equal("uuid-123", result.DocId);
        Assert.Equal(4, result.ChunksCount);
    }

    [Fact]
    public async Task IngestDocumentAsync_SurfacesFastApiDetailOnError()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.BadRequest)
            {
                Content = new StringContent(
                    """{"detail":"不支援的檔案格式: .exe"}""",
                    Encoding.UTF8,
                    "application/json")
            }));

        var client = CreateClient(handler);
        await using var stream = new MemoryStream([1, 2, 3]);
        var ex = await Assert.ThrowsAsync<RagApiException>(() =>
            client.IngestDocumentAsync(stream, "bad.exe", "general"));

        Assert.Equal(HttpStatusCode.BadRequest, ex.StatusCode);
        Assert.Contains("不支援的檔案格式", ex.Message);
    }

    [Fact]
    public async Task DeleteDocumentAsync_SendsDeleteRequest()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent("""{"deleted":true,"doc_id":"abc-123"}""", Encoding.UTF8, "application/json")
            }));

        var client = CreateClient(handler);
        await client.DeleteDocumentAsync("abc-123");

        Assert.Equal(HttpMethod.Delete, handler.LastRequest?.Method);
        Assert.Equal("/api/v1/documents/abc-123", handler.LastRequest?.RequestUri?.AbsolutePath);
    }

    [Fact]
    public async Task ChatAsync_SendsPayloadAndHandlesNullablePageNumber()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK)
            {
                Content = new StringContent(
                    """
                    {
                      "answer": "根據規章內容，核保需檢附心電圖。",
                      "citations": [
                        {
                          "doc_id": "d1",
                          "filename": "leave.pdf",
                          "dept_id": "general",
                          "page_number": 3,
                          "score": 0.87,
                          "snippet": "頁碼片段"
                        },
                        {
                          "doc_id": "d2",
                          "filename": "notes.md",
                          "dept_id": "underwriting",
                          "page_number": null,
                          "score": 0.91,
                          "snippet": "無頁碼片段"
                        }
                      ]
                    }
                    """,
                    Encoding.UTF8,
                    "application/json")
            }));

        var client = CreateClient(handler);
        var response = await client.ChatAsync(new ChatRequest("核保規定為何？", "underwriting", 5));

        Assert.Equal(HttpMethod.Post, handler.LastRequest?.Method);
        Assert.Equal("/api/v1/chat", handler.LastRequest?.RequestUri?.AbsolutePath);
        Assert.NotNull(handler.LastRequestBody);
        using var json = JsonDocument.Parse(handler.LastRequestBody);
        Assert.Equal("核保規定為何？", json.RootElement.GetProperty("question").GetString());
        Assert.Equal("underwriting", json.RootElement.GetProperty("dept_id").GetString());
        Assert.Equal(5, json.RootElement.GetProperty("top_k").GetInt32());

        Assert.Equal(2, response.Citations.Count);
        Assert.Equal(3, response.Citations[0].PageNumber);
        Assert.Null(response.Citations[1].PageNumber);
    }

    [Fact]
    public async Task ChatAsync_ThrowsRagApiExceptionOn502()
    {
        var handler = new StubHttpMessageHandler((_, _) =>
            Task.FromResult(new HttpResponseMessage(HttpStatusCode.BadGateway)
            {
                Content = new StringContent(
                    """{"detail":"無法連線至 LLM 或 Embedding 服務"}""",
                    Encoding.UTF8,
                    "application/json")
            }));

        var client = CreateClient(handler);
        var ex = await Assert.ThrowsAsync<RagApiException>(() =>
            client.ChatAsync(new ChatRequest("測試", "general", 5)));

        Assert.Equal(HttpStatusCode.BadGateway, ex.StatusCode);
        Assert.Contains("無法連線至 LLM", ex.Message);
    }
}
