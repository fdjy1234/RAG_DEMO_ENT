# Enterprise RAG Demo（Docling + Qdrant + LlamaIndex + .NET 10 Blazor）

本專案為可於本地端（Docker Compose / WSL2）一鍵啟動的企業級 RAG 概念驗證（Demo）系統，實作 **結構化文件解析、向量檢索、部門權限 Metadata 過濾隔離** 與 **引用來源稽核 UI**。

## 1. 系統架構與合規說明

```mermaid
flowchart LR
    U["使用者瀏覽器"] --> WEB["web-frontend\n(.NET 10 Blazor Server :5000)"]
    WEB --> API["rag-service\n(FastAPI + Docling + LlamaIndex :8000)"]
    API --> Q["qdrant\n(Vector DB :6333)"]
    API --> LLM["OpenAI 相容 LLM / Embedding\n(Ollama / vLLM / SGLang / OpenAI)"]
```

### 授權與合規原則（Strict）
- 所有核心套件與容器映像皆採免費可內部商用的寬鬆開源授權（**MIT / Apache 2.0 / BSD**）。
- **零中國來源模型與套件**：不使用 RAGFlow、Qwen、BGE、DeepSeek 或 RapidOCR 等套件。
  - `rag-service/requirements.txt` 刻意安裝 IBM 官方 `docling-slim[format-pdf,format-docx,format-markdown,models-local]`，完整保留 Docling `DocumentConverter` 與 TableFormer 版面/表格解析能力，同時排除預設 `docling` meta-package 所帶入的 `rapidocr`。
  - 掃描 PDF 若需 OCR，可透過環境變數 `DOCLING_DO_OCR=true` 啟用 Apache 2.0 授權的 **Tesseract OCR**（支援 `eng` 與 `chi_tra`）。
- 預設 LLM 與 Embedding 介面指向 OpenAI 相容端點：
  - LLM：`gemma3:12b`（Google Gemma）
  - Embedding：`nomic-embed-text`（Nomic AI）

## 2. 專案目錄結構

```text
RAG_DEMO_ENT/
├── docker-compose.yml
├── .env.example
├── README.md
├── sample-docs/                          # 內建繁體中文測試文件
│   ├── general_expense_policy.md         # general：差旅與費用報帳規章
│   ├── general_leave_policy.pdf          # general：員工出勤與請假管理辦法（2 頁含表格）
│   ├── underwriting_guidelines.docx      # underwriting：高額壽險核保指引（含表格，UW-2026-ALPHA）
│   └── it_security_sop.txt               # it：資安事件通報與 PAM 破窗規範（IT-SEC-9901）
├── rag-service/                          # Python FastAPI 後端微服務
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── models/schemas.py
│   │   └── services/
│   │       ├── parser.py
│   │       ├── vector_store.py
│   │       └── rag_engine.py
│   └── tests/                            # pytest 單元與整合測試
├── web-frontend/                         # .NET 10 Blazor Web App（Interactive Server）
│   ├── Dockerfile
│   ├── RagDemo.Web.csproj
│   ├── Program.cs
│   ├── appsettings.json
│   ├── Services/
│   │   ├── RagApiClient.cs
│   │   └── MarkdownRenderer.cs
│   └── Components/
│       ├── Layout/
│       │   ├── MainLayout.razor
│       │   └── NavMenu.razor
│       └── Pages/
│           ├── Chat.razor                # / 主頁面：模擬部門身分問答與可折疊引用來源
│           └── Documents.razor           # /documents 知識庫管理：上傳、部門標籤、清單與刪除
└── tests/
    └── RagDemo.Web.Tests/                # .NET 10 xUnit 測試專案
```

## 3. 快速啟動步驟

### 3.1 前置需求
- Docker Desktop / Docker Engine 與 Docker Compose v2+
- 可存取的 OpenAI 相容推論服務（以下以宿主機 Ollama 為例）：
  ```bash
  ollama pull gemma3:12b
  ollama pull nomic-embed-text
  ```
  > 若改用 vLLM、SGLang、Azure OpenAI 或 OpenAI 官方 API，僅需修改 `.env` 的 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 與 `EMBED_*` 變數，無須更動程式碼。

### 3.2 建立 `.env` 並啟動服務

```bash
cp .env.example .env
# 視需要編輯 .env 中的 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL / EMBED_*

docker compose up --build
```

啟動後各服務端點：
- **前端 Blazor Web App**：`http://localhost:5000`
  - 智能問答（含部門模擬與引用來源）：`http://localhost:5000/`
  - 知識庫管理：`http://localhost:5000/documents`
- **後端 FastAPI Swagger 文件**：`http://localhost:8000/docs`
- **Qdrant Dashboard / REST API**：`http://localhost:6333/dashboard`

## 4. API 測試範例（`curl`）

### 4.1 健康檢查

```bash
curl -s http://localhost:8000/health | jq
```

預期回應：
```json
{
  "status": "ok",
  "qdrant_connected": true,
  "llm_model": "gemma3:12b"
}
```

### 4.2 匯入內建範例文件（`POST /api/v1/documents/ingest`）

```bash
# 1. 公開規章 (general)
curl -s -X POST http://localhost:8000/api/v1/documents/ingest \
  -F "dept_id=general" \
  -F "file=@sample-docs/general_expense_policy.md" | jq

curl -s -X POST http://localhost:8000/api/v1/documents/ingest \
  -F "dept_id=general" \
  -F "file=@sample-docs/general_leave_policy.pdf" | jq

# 2. 核保部機密指引 (underwriting)
curl -s -X POST http://localhost:8000/api/v1/documents/ingest \
  -F "dept_id=underwriting" \
  -F "file=@sample-docs/underwriting_guidelines.docx" | jq

# 3. 資訊部機密 SOP (it)
curl -s -X POST http://localhost:8000/api/v1/documents/ingest \
  -F "dept_id=it" \
  -F "file=@sample-docs/it_security_sop.txt" | jq
```

### 4.3 查詢已匯入文件清單（`GET /api/v1/documents`）

```bash
# 全部文件
curl -s http://localhost:8000/api/v1/documents | jq

# 僅篩選核保部
curl -s "http://localhost:8000/api/v1/documents?dept_id=underwriting" | jq
```

### 4.4 部門權限過濾問答測試（`POST /api/v1/chat`）

```bash
# 以 general 身分詢問核保規定：不會檢索到 underwriting_guidelines.docx
curl -s -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "保額超過三千萬需要哪些核保體檢與財力證明？",
    "dept_id": "general",
    "top_k": 5
  }' | jq

# 以 underwriting 身分詢問同一題：可檢索 underwriting + general，不會看到 it 文件
curl -s -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "保額超過三千萬需要哪些核保體檢與財力證明？",
    "dept_id": "underwriting",
    "top_k": 5
  }' | jq

# 以 it 身分詢問 P1 資安事件：可檢索 it + general，不會看到 underwriting 文件
curl -s -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "發生 P1 資安事件的通報時限與 PAM 破窗輪替規定為何？",
    "dept_id": "it",
    "top_k": 5
  }' | jq
```

### 4.5 刪除文件（`DELETE /api/v1/documents/{doc_id}`）

```bash
curl -s -X DELETE "http://localhost:8000/api/v1/documents/<doc_id>" | jq
```

## 5. 本地開發與驗證指令

### Python 後端（`rag-service`）
```bash
python3 -m compileall rag-service/app
PYTHONPATH=rag-service .venv/bin/pytest rag-service/tests -v
```

### .NET 10 前端（`web-frontend`）
```bash
dotnet build web-frontend
dotnet test tests/RagDemo.Web.Tests
```

## 6. 保險業公開資訊觀測站條款自動下載與匯入

本系統內建保險業公開資訊觀測站（`https://ins-info.ib.gov.tw`）條款批次下載與 RAG 轉入工具，支援輸入 **8 碼公司統編**（例如新光產物 `03458403`）自動辨識產險/壽險、掃描全部商品分頁、下載條款 PDF（支援斷點續傳與 SQLite 清單紀錄），並批次解析寫入 Qdrant 向量庫。

### 6.1 透過 Web UI 操作
開啟 `http://localhost:5000/insurance`：
1. 輸入 8 碼統編（或由官方 52 家產/壽險公司下拉選單選取）。
2. 選擇執行模式（下載並匯入 RAG / 僅下載 / 僅匯入）、部門標籤與並發下載數。
3. 點擊「開始同步」，即時監控掃描、下載與向量化進度。

### 6.2 透過命令列腳本（Host CLI，無額外相依套件）
```powershell
# 列出官方 52 家產險/壽險公司與統編
py scripts/sync_insurance_clauses.py --list-companies

# 測試前 10 筆商品
py scripts/sync_insurance_clauses.py --uid 03458403 --max-products 10

# 下載並匯入該統編全部條款（支援中斷後續傳）
py scripts/sync_insurance_clauses.py --uid 03458403 --concurrency 6

# 僅查詢本機已同步統計
py scripts/sync_insurance_clauses.py --uid 03458403 --status-only
```

下載的原始條款檔案與 SQLite 同步紀錄位於 `./data/insurance_clauses/<統編>/`。

## 7. 離線內網部署提醒

首次使用 Docling 解析 PDF 時，會自動從 Hugging Face 下載 IBM Docling 版面分析與 TableFormer 模型（約數百 MB）。若部署環境為完全離線內網，可於 `rag-service/Dockerfile` 的建置階段預先下載模型並固定 `HF_HOME` 快取路徑，或透過 Docker Volume 掛載已核准的本地模型快取目錄。
