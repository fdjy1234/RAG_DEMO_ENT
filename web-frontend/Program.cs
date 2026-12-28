using RagDemo.Web.Components;
using RagDemo.Web.Services;

var builder = WebApplication.CreateBuilder(args);

builder.Services.AddRazorComponents()
    .AddInteractiveServerComponents();

var ragApiBaseUrl = builder.Configuration["RAG_API_BASE_URL"]
    ?? builder.Configuration["RagApiBaseUrl"]
    ?? "http://localhost:8000";

builder.Services.AddHttpClient<RagApiClient>(client =>
{
    client.BaseAddress = new Uri(ragApiBaseUrl.TrimEnd('/') + "/");
    client.Timeout = TimeSpan.FromMinutes(5);
});

builder.Services.AddSingleton<MarkdownRenderer>();

var app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseExceptionHandler("/Error", createScopeForErrors: true);
}

app.UseStatusCodePagesWithReExecute("/not-found", createScopeForStatusCodePages: true);
app.UseAntiforgery();

app.MapStaticAssets();
app.MapRazorComponents<App>()
    .AddInteractiveServerRenderMode();

app.Run();
