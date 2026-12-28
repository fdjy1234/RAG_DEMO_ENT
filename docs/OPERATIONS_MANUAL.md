# Enterprise RAG Demo 操作手冊（Operations Manual）

適用專案：`fdjy1234/RAG_DEMO_ENT`  
技術棧：**IBM Docling + Qdrant + LlamaIndex + FastAPI + .NET 10 Blazor（Interactive Server）**  
授權合規：全數採用 MIT / Apache 2.0 / BSD 開源授權，零中國來源模型與套件。

---

## 1. 系統總覽與環境需求

本系統透過 Docker Compose 在單一內部橋接網路 `rag-net` 上編排三個核心服務，並透過 OpenAI 相容 API 介面連接外部或宿主機的 LLM 與 Embedding 服務。

### 1.1 硬體與軟體前置需求

| 項目 | 最低建議 | 備註 |
| :--- | :--- | :--- |
| 作業系統 | Linux / macOS / Windows（WSL2） | 建議於 WSL2 Ubuntu 環境執行 Docker Compose |
| Docker | Docker Engine 24+ & Compose v2+ | 需支援 `host.docker.internal:host-gateway` |
| 記憶體（RAM） | 8 GB（含 Ollama 建議 16 GB+） | Docling 版面與 TableFormer 模型首次載入需額外記憶體 |
| 磁碟空間 | 10 GB 可用空間 | 含容器映像檔、Docling 模型快取與 Qdrant 資料卷 |
| LLM / Embedding | Ollama / vLLM / SGLang / OpenAI / Azure OpenAI | 須提供 OpenAI 相容 `/v1/embeddings` 與 `/v1/chat/completions` |

### 1.2 服務埠號與網路拓撲

| 服務名稱 | 容器名稱 | 宿主機埠號 → 容器埠號 | 持久化掛載卷 | 說明 |
| :--- | :--- | :--- | :--- | :--- |
| `web-frontend` | `rag-web-frontend` | `5000 → 8080` | — | .NET 10 Blazor Web UI（`/` 與 `/documents`） |
| `rag-service` | `rag-service` | `8000 → 8000` | `./data/uploads → /app/uploads` | FastAPI 後端、Docling 解析、LlamaIndex 編排 |
| `qdrant` | `rag-qdrant` | `6333 → 6333` | `./data/qdrant → /qdrant/storage` | Qdrant 向量資料庫與 Web Dashboard |

---

## 2. 部署與啟動流程

### 2.1 取得專案原始碼

```bash
git clone https://github.com/fdjy1234/RAG_DEMO_ENT.git
cd RAG_DEMO_ENT
```

### 2.2 準備 OpenAI 相容 LLM 與 Embedding 模型

以宿主機 **Ollama** 為例，先拉取預設的兩個非中國來源免費商用模型：

```bash
ollama pull gemma3:12b
ollama pull nomic-embed-text
```

> **提示（Linux / WSL2 容器連回宿主機 Ollama）**：  
> 預設 Ollama 僅監聽 `127.0.0.1:11434`。若 `rag-service` 容器無法透過 `http://host.docker.internal:11434/v1` 連線，請將宿主機的環境變數設為 `OLLAMA_HOST=0.0.0.0` 後重啟 Ollama 服務（詳見第 7 節排查）。

### 2.3 設定 `.env` 環境變數

```bash
cp .env.example .env
```

完整 `.env` 參數參考表：

| 變數名稱 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `QDRANT_URL` | `http://qdrant:6333` | Qdrant 服務位址（Docker 內部使用服務名稱） |
| `QDRANT_COLLECTION` | `enterprise_docs` | Qdrant Collection 名稱 |
| `LLM_BASE_URL` | `http://host.docker.internal:11434/v1` | OpenAI 相容 LLM Base URL（必須含 `/v1`） |
| `LLM_API_KEY` | `ollama` | LLM API Key（Ollama 可填任意字串） |
| `LLM_MODEL` | `gemma3:12b` | 對話生成模型名稱 |
| `EMBED_BASE_URL` | `http://host.docker.internal:11434/v1` | OpenAI 相容 Embedding Base URL |
| `EMBED_API_KEY` | `ollama` | Embedding API Key |
| `EMBED_MODEL` | `nomic-embed-text` | 向量化模型名稱 |
| `RAG_API_BASE_URL` | `http://rag-service:8000` | Blazor 前端呼叫後端 API 的位址 |
| `DOCLING_DO_OCR` | `false` | 掃描型 PDF 若無內嵌文字層，改設為 `true` 啟用 Tesseract OCR（`eng` + `chi_tra`） |

#### 常見推論端點切換範例

- **改接 OpenAI 官方 API**：
  ```env
  LLM_BASE_URL=https://api.openai.com/v1
  LLM_API_KEY=sk-your-key
  LLM_MODEL=gpt-4o-mini
  EMBED_BASE_URL=https://api.openai.com/v1
  EMBED_API_KEY=sk-your-key
  EMBED_MODEL=text-embedding-3-small
  ```
- **改接公司內網 vLLM / SGLang 伺服器**：
  ```env
  LLM_BASE_URL=http://10.0.10.50:8000/v1
  LLM_API_KEY=internal-token
  LLM_MODEL=google/gemma-3-12b-it
  ```

### 2.4 一鍵啟動與健康檢查

```bash
# 建置映像並於前景啟動（首次建置需下載基礎映像與 CPU PyTorch）
docker compose up --build

# 或於背景啟動
docker compose up -d --build
```

啟動完成後確認三個服務狀態：

```bash
# 1. 查看容器狀態
docker compose ps

# 2. 驗證後端健康檢查（預期 qdrant_connected 為 true）
curl -s http://localhost:8000/health
```

預期回應：
```json
{
  "status": "ok",
  "qdrant_connected": true,
  "llm_model": "gemma3:12b"
}
```

---

## 3. Web UI 操作教學

開啟瀏覽器前往 `http://localhost:5000`。

### 3.1 頂部連線狀態燈號判讀

頁面頂部右側會每 **15 秒** 自動輪詢後端 `/health`，也可隨時點擊「**重新檢測**」按鈕立即檢查：

| 燈號顏色 | 顯示文字 | 含義與處理方式 |
| :--- | :--- | :--- |
| 綠燈 | `後端與 Qdrant 正常` | `rag-service` 與 `qdrant` 皆連線正常，右側同步顯示目前 `LLM_MODEL` |
| 黃燈 | `Qdrant 未連線` | `rag-service` 可達，但無法連線至 `qdrant`（請檢查 `docker compose ps` 與 `QDRANT_URL`） |
| 紅燈 | `後端未連線` | 前端無法連線至 `rag-service`（請確認容器啟動狀態與 `RAG_API_BASE_URL`） |

### 3.2 知識庫管理（`/documents`）

點擊左側選單「**知識庫管理**」進入文件管理頁面：

1. **上傳與匯入新文件**
   - 點擊檔案選擇器，支援副檔名：`.pdf`、`.docx`、`.txt`、`.md`（**單檔上限 50 MB**；純文字檔自動相容 UTF-8、UTF-8 BOM 與繁中 Big5/CP950）。
   - 於「**部門權限分類**」下拉選單指定歸屬部門：
     - `公開規章 (general)`：全體部門皆可檢索。
     - `核保部 (underwriting)`：僅 `underwriting` 可檢索。
     - `資訊部 (it)`：僅 `it` 可檢索。
   - 點擊「**上傳並建立索引**」，畫面會顯示藍色進度提示與 spinner。
   - **首次執行提醒**：第一次匯入 PDF 或 DOCX 時，Docling 會自動下載版面分析與 TableFormer 模型（約數百 MB），可能需要數十秒，請勿關閉頁面。完成後上方會顯示成功訊息與建立的 `chunks_count`。
2. **查詢與篩選清單**
   - 右上角下拉選單可依「全部部門 / 公開規章 / 核保部 / 資訊部」篩選，點擊「**重新整理**」可重新向 Qdrant 拉取清單。
   - 表格列出檔名、UUID（`doc_id`）、部門標籤 Badge 與上傳時間。
3. **兩段式刪除文件**
   - 點擊該列「**刪除**」按鈕後，會切換為「**確認刪除**」與「**取消**」按鈕（避免誤刪）。
   - 確認後系統會**同步刪除** Qdrant 中該 `doc_id` 的所有向量切片，以及宿主機 `./data/uploads/{doc_id}_{filename}` 原始檔案。

### 3.3 智能問答（`/`）

點擊左側選單「**智能問答**」進入主問答頁面：

1. **切換模擬使用者部門身分**：上方「模擬使用者部門身分」下拉選單可即時切換 `general`、`underwriting`、`it`。右側標籤會同步顯示實際套用的 Qdrant Metadata Filter 條件：
   - `general` → `dept_id == "general"`
   - `underwriting` → `dept_id IN ["underwriting", "general"]`
   - `it` → `dept_id IN ["it", "general"]`
2. **調整檢索切片數（Top-K）**：可選擇 `3`、`5`（預設）或 `8` 筆切片送入 LLM 作為參考上下文。
3. **快速提問與對話**：可直接點擊畫面中央（或輸入框上方）的範例提問膠囊，或自行輸入問題後點擊「**送出提問**」。
4. **檢視回答與引用來源（Citations）稽核**：
   - AI 回答支援繁中 Markdown 排版（標題、粗體、條列清單與表格），且已停用原始 HTML 渲染防止 XSS。
   - 每則 AI 回答下方附有「**引用來源 (Citations)**」折疊按鈕與筆數徽章。展開後可逐筆稽核：
     - 來源檔名（`filename`）
     - 所屬部門標籤（`dept_id`）
     - PDF 頁碼（`第 X 頁`，無頁碼格式則省略）
     - 向量相似度分數（`Score`）
     - 原文摘錄片段（`snippet`，最長 400 字元）
5. **清除對話**：點擊工具列「**清除對話**」即可重設目前畫面對話紀錄（不影響知識庫文件）。

---

## 4. 權限隔離標準演示腳本（使用內建 `sample-docs/`）

### 4.1 先依序匯入 4 份範例文件

前往 `/documents` 頁面，依下表上傳 `sample-docs/` 目錄內的檔案：

| 檔名 | 指定部門（`dept_id`） | 文件重點內容 |
| :--- | :--- | :--- |
| `general_expense_policy.md` | `general` | 差旅膳食 NT$800/日、住宿上限表、15 工作日內報帳、逾 NT$50,000 副總核准 |
| `general_leave_policy.pdf` | `general` | 2 頁 PDF：彈性上下班（第 1 頁）、特休/病假/婚假/喪假天數表（第 2 頁） |
| `underwriting_guidelines.docx` | `underwriting` | 保額逾 3,000 萬體檢與財力標準表格、追蹤代碼 `UW-2026-ALPHA` |
| `it_security_sop.txt` | `it` | P1 資安事件 30 分鐘通報 CISO、PAM 破窗每 4 小時輪替、代碼 `IT-SEC-9901` |

### 4.2 驗證對照測試案例

回到 `/` 智能問答頁面，依序執行下列 4 組對照測試：

| 步驟 | 模擬身分 | 提問內容 | 預期檢索行為與驗證重點 |
| :---: | :--- | :--- | :--- |
| 1 | `general` | `保額超過三千萬需要哪些核保體檢與財力證明？` | **權限隔離成功**：引用來源僅會出現 `general` 文件，不會命中 `underwriting_guidelines.docx` 或 `UW-2026-ALPHA` |
| 2 | `underwriting` | `保額超過三千萬需要哪些核保體檢與財力證明？` | **授權存取成功**：引用來源命中 `underwriting_guidelines.docx`，回答包含心電圖、兩年綜所稅核定通知書與 `UW-2026-ALPHA`，且不含任何 `it` 文件 |
| 3 | `it` | `發生 P1 資安事件的通報時限與 PAM 破窗輪替規定為何？` | **跨部門隔離成功**：引用來源命中 `it_security_sop.txt`，回答包含 `30 分鐘`、`4 小時` 與 `IT-SEC-9901`，且不含任何 `underwriting` 文件 |
| 4 | `general` | `特休與婚假天數規定為何？` | **PDF 頁碼稽核成功**：引用來源命中 `general_leave_policy.pdf` 並標註 `第 2 頁`（特休滿半年 3 日、滿一年 7 日；婚假 8 日） |

---

## 5. API 操作與維運工具

除了 Web UI 外，系統亦提供完整的 Swagger UI 與 Qdrant 管理介面：

- **FastAPI Swagger 互動文件**：`http://localhost:8000/docs`
- **Qdrant Dashboard**：`http://localhost:6333/dashboard`

### 5.1 常用 `curl` 指令速查

```bash
# 1. 健康檢查
curl -s http://localhost:8000/health | jq

# 2. 匯入文件
curl -s -X POST http://localhost:8000/api/v1/documents/ingest \
  -F "dept_id=general" \
  -F "file=@sample-docs/general_leave_policy.pdf" | jq

# 3. 查詢全部 / 特定部門文件清單
curl -s http://localhost:8000/api/v1/documents | jq
curl -s "http://localhost:8000/api/v1/documents?dept_id=underwriting" | jq

# 4. 權限隔離問答
curl -s -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"question":"發生 P1 資安事件的通報時限？","dept_id":"it","top_k":5}' | jq

# 5. 刪除指定文件
curl -s -X DELETE "http://localhost:8000/api/v1/documents/<doc_id>" | jq
```

---

## 6. 資料備份、日誌監控與離線內網部署

### 6.1 常用 Docker Compose 維運指令

```bash
# 查看各服務即時日誌
docker compose logs -f rag-service
docker compose logs -f web-frontend
docker compose logs -f qdrant

# 僅重建並重啟單一服務
docker compose up -d --build web-frontend

# 停止服務（保留 ./data 向量與上傳檔案）
docker compose down

# 完整清除容器與網路（注意：./data 為宿主機 bind mount，須手動刪除才會清空資料）
docker compose down -v
```

### 6.2 備份與還原資料

系統的持久化資料全部位於專案根目錄的 `./data/` 下：
- `./data/qdrant`：Qdrant 向量索引與 Payload Metadata
- `./data/uploads`：原始上傳檔案（`{doc_id}_{filename}`）

**建議冷備份步驟**：
```bash
docker compose stop qdrant rag-service
tar -czf rag-backup-$(date +%Y%m%d).tar.gz data/
docker compose start qdrant rag-service
```

### 6.3 離線內網部署建議

1. 在可連網環境中預先下載 Docling 版面分析與 TableFormer 模型至固定目錄（透過 `HF_HOME` 環境變數）。
2. 將模型快取目錄打包至離線環境，並在 `docker-compose.yml` 的 `rag-service` 中新增唯讀掛載與 `HF_HUB_OFFLINE=1` 環境變數（或於 `rag-service/Dockerfile` 建置階段預載）。
3. 前端 UI 未依賴任何外部 CDN（Bootstrap 5 皆為本機靜態資源），可於完全離線內網正常顯示。

---

## 7. 常見問題排查（Troubleshooting）

| 問題現象 | 可能原因 | 解決方式 |
| :--- | :--- | :--- |
| 問答時出現 **HTTP 502** `無法連線至 LLM 或 Embedding 服務` | 宿主機 Ollama 未啟動、僅綁定 `127.0.0.1`，或模型尚未下載 | 1. 確認宿主機已執行 `ollama list` 且包含 `.env` 指定的模型。<br>2. 設定 `OLLAMA_HOST=0.0.0.0` 後重啟 Ollama。<br>3. 從容器測試連通性：`docker exec rag-service curl -s http://host.docker.internal:11434/v1/models`。 |
| WSL2 / Linux 防火牆阻擋 `host.docker.internal:11434` | UFW 或 firewalld 阻擋來自 Docker 網橋（`docker0` / `br-*`）的流量 | 開放 Docker 子網段連入 TCP 11434（例如 `sudo ufw allow from 172.16.0.0/12 to any port 11434 proto tcp`）。 |
| 首次上傳 PDF 耗時 30–60 秒或看似卡住 | Docling 首次解析 PDF 正在自動下載版面分析模型 | 可執行 `docker compose logs -f rag-service` 觀察下載進度；完成一次後即會快取於容器內，後續解析僅需數秒。 |
| 上傳掃描影像 PDF 後回傳「文件解析後無有效文字內容」 | 掃描檔無內嵌文字層，且預設 `DOCLING_DO_OCR=false` | 於 `.env` 設定 `DOCLING_DO_OCR=true` 後執行 `docker compose up -d rag-service`，系統將啟用 Apache 2.0 Tesseract OCR（`eng` + `chi_tra`）。 |
| 更換 `EMBED_MODEL` 後匯入或查詢失敗（維度不符錯誤） | 舊 Qdrant Collection 的向量維度與新 Embedding 模型不同（例如 768 → 1536） | 修改 `.env` 的 `QDRANT_COLLECTION`（建立新集合），或刪除舊集合後重新匯入文件。 |
| 上傳大型檔案失敗或讀取中斷 | 檔案超過前端 50 MB 限制或連線逾時 | 確認單檔小於 50 MB；若需更大檔案，可同步調整 `web-frontend/Components/Pages/Documents.razor` 的 `MaxUploadBytes` 與反向代理上限。 |
| 上傳舊版 `.txt` 出現亂碼或無法解析 | 檔案編碼非 UTF-8 | 系統已內建 `utf-8-sig` → `utf-8` → `cp950` → `big5` 自動偵測順序；若仍異常，建議先轉存為 UTF-8 編碼後重新上傳。 |
| 頂部狀態列顯示紅燈 `後端未連線` | `rag-service` 啟動中或發生錯誤退出 | 執行 `docker compose ps` 與 `docker compose logs --tail=50 rag-service` 排查啟動異常，待正常後點擊頂部「重新檢測」。 |

---

## 8. 開發與自動化測試驗證指令

若修改程式碼後需重新執行驗證：

```bash
# Python 語法與匯入檢查
python3 -m compileall rag-service/app

# Python 單元與權限隔離整合測試（pytest）
PYTHONPATH=rag-service .venv/bin/pytest rag-service/tests -v

# .NET 10 前端編譯檢查
dotnet build web-frontend --no-incremental

# .NET 10 xUnit 測試
dotnet test tests/RagDemo.Web.Tests
```
