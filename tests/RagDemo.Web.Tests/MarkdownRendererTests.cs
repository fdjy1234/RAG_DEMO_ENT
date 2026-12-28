using RagDemo.Web.Services;

namespace RagDemo.Web.Tests;

public sealed class MarkdownRendererTests
{
    [Fact]
    public void ToHtml_RendersTablesBoldListsAndLineBreaks()
    {
        var renderer = new MarkdownRenderer();
        var markdown = """
            **重要規定**
            第一行
            第二行

            - 項目一
            - 項目二

            | 職級 | 上限 |
            | --- | --- |
            | G1 | NT$3,200 |
            """;

        var html = renderer.ToHtml(markdown);

        Assert.Contains("<strong>重要規定</strong>", html);
        Assert.Contains("<ul>", html);
        Assert.Contains("<li>項目一</li>", html);
        Assert.Contains("<table", html);
        Assert.Contains("NT$3,200", html);
        Assert.Contains("<br />", html);
    }

    [Fact]
    public void ToHtml_EscapesRawHtmlToPreventXss()
    {
        var renderer = new MarkdownRenderer();
        var html = renderer.ToHtml("安全內容 <script>alert(1)</script>");

        Assert.DoesNotContain("<script>", html);
        Assert.Contains("&lt;script&gt;alert(1)&lt;/script&gt;", html);
    }

    [Fact]
    public void ToHtml_ReturnsEmptyStringForNullOrWhitespace()
    {
        var renderer = new MarkdownRenderer();
        Assert.Equal(string.Empty, renderer.ToHtml(null));
        Assert.Equal(string.Empty, renderer.ToHtml("   "));
    }
}
