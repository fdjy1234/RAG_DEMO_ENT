```markdown
# Enterprise RAG Demo Specification (Docling + Qdrant + LlamaIndex + .NET 10 Blazor)

## 1. 專案目標與合規限制
建立一個可在本地端（Docker Compose / WSL2）一鍵啟動的企業級 RAG 概念驗證（Demo）專案。

- **授權與合規要求（Strict）：**
  - 所有使用的套件與映像檔必須為免費可內部商用的開源授權（MIT / Apache 2.0）。
  - 禁止使用任何中國來源的開源模型、框架或套件（例如不可使用 RAGFlow、Qwen、BGE、DeepSeek 等）。
- **核心技術棧：**
  - **文件解析：** Docling (IBM, MIT) — 解析 PDF/DOCX/表格並轉為結構化 Markdown。
  - **向量資料庫：** Qdrant (Apache 2.0) — 儲存向量與 Payload Metadata，實作部門權限過濾。
  - **RAG 編排層：** LlamaIndex (MIT) — 負責 Markdown 切分、Embedding 呼叫與檢索問答。
  - **後端 API：** Python 3.11+ / FastAPI。
  - **前端 UI：** .NET 10 Blazor Web App（Interactive Server 模式）。
  - **LLM / Embedding 介面：** 透過環境變數支援任何 **OpenAI 相容 API**（如 Ollama、SGLang、vLLM、Azure OpenAI 或 OpenAI 官方），預設可指向本地端 `http://host.docker.internal:11434/v1`（Ollama）或由 `.env` 設定。

## 2. 專案目錄結構
請建立以下清晰的 Monorepo 結構：

```text
enterprise-rag-demo/
├── docker-compose.yml
├── .env.example
├── README.md
├── sample-docs/                 # 放置測試用說明文件
├── rag-service/                 # Python 後端微服務 (Docling + LlamaIndex + Qdrant)
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py              # FastAPI 入口與路由
│   │   ├── config.py            # 環境變數設定 (Pydantic Settings)
│   │   ├── services/
│   │   │   ├── parser.py        # Docling PDF/DOCX 解析封裝
│   │   │   ├── vector_store.py  # Qdrant Client 與 Collection 初始化
│   │   │   └── rag_engine.py    # LlamaIndex 切分、寫入與檢索問答
│   │   └── models/
│   │       └── schemas.py       # Request / Response DTO
└── web-frontend/                # .NET 10 Blazor Web App 前端
    ├── Dockerfile
    ├── RagDemo.Web.csproj
    ├── Program.cs
    ├── appsettings.json
    ├── Services/
    │   └── RagApiClient.cs      # Typed HttpClient 呼叫 rag-service
    └── Components/
        ├── Layout/
        │   └── NavMenu.razor
        └── Pages/
            ├── Chat.razor       # 主頁面：模擬部門身分與 RAG 對話、引用來源展開
            └── Documents.razor  # 知識庫管理：上傳文件、指定部門標籤、列表與刪除

```

## 3. 環境變數與 Docker Compose 規格

建立 `.env.example` 包含以下設定：

```env
# Qdrant
QDRANT_URL=http://qdrant:6333
QDRANT_COLLECTION=enterprise_docs

# OpenAI-Compatible LLM & Embedding (可替換為本地 SGLang / vLLM / Ollama 或雲端 API)
LLM_BASE_URL=[http://host.docker.internal:11434/v1](http://host.docker.internal:11434/v1)
LLM_API_KEY=ollama
LLM_MODEL=gemma3:12b

EMBED_BASE_URL=[http://host.docker.internal:11434/v1](http://host.docker.internal:11434/v1)
EMBED_API_KEY=ollama
EMBED_MODEL=nomic-embed-text

# Frontend -> Backend
RAG_API_BASE_URL=http://rag-service:8000

```

`docker-compose.yml` 需定義三個服務並使用同一個內部網路 `rag-net`：

1. `qdrant`: 映像檔 `qdrant/qdrant:latest`，掛載 volume `./data/qdrant:/qdrant/storage`，暴露 `6333`。
2. `rag-service`: 由 `./rag-service` 建置，依賴 `qdrant`，掛載 `./data/uploads:/app/uploads` 儲存原始檔，暴露 `8000`。設定 `extra_hosts: ["host.docker.internal:host-gateway"]` 以便連回宿主機 LLM。
3. `web-frontend`: 由 `./web-frontend` 建置，依賴 `rag-service`，暴露 `5000:8080`。

## 4. 後端 API 契約 (`rag-service`)

### 4.1 權限隔離規則

所有寫入 Qdrant 的 Point Payload 必須包含：

* `doc_id` (string, UUID)
* `filename` (string)
* `dept_id` (string, 例如：`general`、`underwriting`、`it`)
* `page_number` (int, 若可取得)
* `uploaded_at` (ISO 8601 string)

### 4.2 Endpoints

1. `GET /health`
* 回傳 `{ "status": "ok", "qdrant_connected": true, "llm_model": "..." }`。


2. `POST /api/v1/documents/ingest`
* Content-Type: `multipart/form-data`
* 參數：`file` (支援 `.pdf`, `.docx`, `.txt`, `.md`)、`dept_id` (string，預設 `general`)。
* 流程：
1. 儲存檔案至 `/app/uploads/{doc_id}_{filename}`。
2. 若為 `.pdf` 或 `.docx`，呼叫 **Docling (`DocumentConverter`)** 轉為保留標題與表格的 Markdown。
3. 使用 **LlamaIndex (`MarkdownNodeParser` 或 `SentenceSplitter`)** 進行切分，並附加 Metadata（`doc_id`, `filename`, `dept_id`, `page_number`）。
4. 呼叫 Embedding API 並寫入 Qdrant。


* 回傳：`{ "doc_id": "...", "filename": "...", "dept_id": "...", "chunks_count": 12 }`。


3. `GET /api/v1/documents`
* Optional query param: `dept_id`。
* 回傳已匯入文件清單：`[{ "doc_id": "...", "filename": "...", "dept_id": "...", "uploaded_at": "..." }]`。


4. `DELETE /api/v1/documents/{doc_id}`
* 刪除 Qdrant 中對應 `doc_id` 的所有向量點，並刪除 `/app/uploads` 中的對應檔案。


5. `POST /api/v1/chat`
* Request Body:
```json
{
  "question": "報帳流程有哪些規定？",
  "dept_id": "general",
  "top_k": 5
}

```


* 檢索邏輯：在 Qdrant 套用 Metadata Filter，只允許檢索 `dept_id == request.dept_id` 或 `dept_id == "general"` 的資料切片。
* Response Body:
```json
{
  "answer": "根據規章內容...",
  "citations": [
    {
      "doc_id": "...",
      "filename": "expense_policy.pdf",
      "dept_id": "general",
      "page_number": 3,
      "score": 0.87,
      "snippet": "摘錄的原文片段..."
    }
  ]
}

```





## 5. 前端 UI 規格 (`web-frontend` - .NET 10 Blazor)

* 使用乾淨的 **Bootstrap 5**（.NET 10 Blazor 範本內建，不引入額外付費 UI 套件）。
* **全域狀態/頂部列：** 顯示後端 `/health` 連線狀態燈號。
* **頁面一：知識庫管理 (`/documents`)**
* 提供檔案上傳表單（`InputFile`），支援選擇部門分類（`general` 公開規章 / `underwriting` 核保部 / `it` 資訊部）。
* 顯示上傳處理中進度提示（Docling 解析需要數秒至數十秒）。
* 表格列出已上傳文件（檔名、部門標籤 Badge、上傳時間、刪除按鈕）。


* **頁面二：智能問答 (`/`)**
* 左側或上方提供「模擬使用者部門」下拉選單（切換 `general` / `underwriting` / `it`），用來驗證 **Qdrant Metadata 權限過濾**效果。
* 對話區顯示使用者提問與 AI 回答（支援基本的換行與 Markdown 渲染，可使用開源 `Markdig` 套件）。
* AI 回答下方附帶**可折疊的「引用來源 (Citations)」卡片**，顯示檔名、部門、頁碼、相似度分數與原文摘錄（`snippet`），方便稽核比對。



## 6. 實作與驗證要求（Verification Loop）

Antigravity 完成程式碼撰寫後，請自行執行以下檢查：

1. **Python 檢查：** 確認 `rag-service/app` 無語法與匯入錯誤（`python -m compileall rag-service/app`）。
2. **.NET 建置檢查：** 在 `web-frontend/` 執行 `dotnet build`，確保在 .NET 10 SDK 下編譯零錯誤。
3. **文件完整度：** 在 `README.md` 寫明啟動步驟（`cp .env.example .env` -> 填入 LLM/Embedding URL -> `docker compose up --build`），以及如何使用 `curl` 測試 `/api/v1/documents/ingest` 與 `/api/v1/chat`。

```

---

### 給您的啟動小提醒
1. **模型端點預設：** 規格書中已預設透過 OpenAI 相容介面連回宿主機的 Ollama（`nomic-embed-text` 與 `gemma3:12b`，皆非中國來源且免費商用）。如果您在 Demo 時想直接改用雲端 API 或公司內部的推論伺服器，只要改 `.env` 裡的 `LLM_BASE_URL` 與 `EMBED_BASE_URL` 即可，不用動程式碼。
2. **Docling 首次執行：** 第一次解析 PDF 時，Docling 會自動下載版面分析模型（約數百 MB）。若您的測試環境是完全離線的內網，之後可以在 `rag-service/Dockerfile` 裡加上預先下載模型的指令。

<ElicitationsGroup message="需要我幫您把這份 Demo 規格再往前推進一步嗎？">
  <Elicitation label="補上離線環境預載 Docling 模型的 Dockerfile 寫法" query="請幫我寫一份適用於企業離線內網環境的 rag-service Dockerfile，在 build 階段就預先下載 Docling 所需的版面識別與 OCR 模型。"/>
  <Elicitation label="加上 Qdrant 混合檢索 (Dense + Sparse BM25) 規格" query="請幫我修改上述 specs 中的檢索邏輯，加入 Qdrant 原生的 Sparse Vector (BM25) 與 Dense Vector 混合檢索設計。"/>
  <Elicitation label="加入模擬 Oracle 19.26 結構化查詢的 Tool 介面" query="請在這份 RAG Demo 規格中加入一個 Mock 介面，示範如何讓後端 Agent 同時呼叫 Qdrant 查文件與呼叫 .NET API 查 Oracle 19.26 的唯讀 View。"/>
</ElicitationsGroup>

```
