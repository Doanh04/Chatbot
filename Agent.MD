# Ghi chú dự án cho agent

Tài liệu này mô tả **code hiện tại**, không phải danh sách tính năng dự kiến. Mỗi khi bắt đầu việc mới, đọc lại các file liên quan và `git status --short`; code là nguồn sự thật nếu tài liệu đã lệch. Cập nhật file này trong cùng thay đổi khi kiến trúc, API, cấu hình, lệnh chạy hoặc quy ước bên dưới thay đổi. Không tự động ghi đè thông tin từ code mới bằng mô tả cũ.

## Tổng quan

- Workspace gồm `BackendChatbot/` (Java 21, Spring Boot 4.1.2), `ChatBot/` (Python >=3.12, FastAPI, SQLAlchemy async), và `compose.yaml` chạy hai service cùng PostgreSQL 17, Redis 7 và Qdrant.
- Backend quản lý đăng ký, đăng nhập, JWT, vai trò và bảng `users`. Python quản lý metadata thư mục, file, phiên chat, tin nhắn; cung cấp endpoint chat thử với Ollama.
- `FrontendChatbot/` hiện chưa có source. `benchmarks/airllm70b/` là benchmark riêng. `ChatBot_git_backup/` là bản sao Git chưa được track, không phải source chính. Các thư mục này không được suy diễn thành thành phần đang chạy của ứng dụng.
- Đọc `README.md`, `BackendChatbot/README.md`, `ChatBot/README.md` để biết ví dụ sử dụng; đối chiếu với code trước khi sửa vì README có thể chưa theo kịp các thay đổi chưa commit.

## Bản đồ code

| Phần | Điểm vào / nơi sửa |
| --- | --- |
| Compose và biến môi trường | `compose.yaml`, `.env.example`; `.env` ở root và không được commit |
| Auth API | `BackendChatbot/src/main/java/com/chatbot/backend/Controler/auth/AuthController.java`, `Service/auth/AuthService.java` |
| Bảo mật và phản hồi lỗi | `Configuration/SecurityConfig.java`, `Configuration/JwtConfig.java`, `exception/`, `DTO/response/ApiResponse.java` |
| Schema auth | `BackendChatbot/src/main/resources/db/migration/`; Flyway chạy khi backend khởi động |
| Python HTTP API | `ChatBot/src/chatbot/api/app.py` (gắn router), `api/knowledge_folder.py` (CRUD folder), `api/knowledge_file.py` (CRUD + upload R2/download/reindex file), `api/chat_session.py` (CRUD session + RAG `/ask`), `schemas/` (toàn bộ Pydantic schemas: `auth.py`, `chat_session.py`, `chunking.py`, `indexing.py`, `knowledge_folder.py`, `knowledge_file.py`, `parser.py`, `storage.py`, `vector_store.py`), `api/auth.py` (xác thực JWT; test tại `ChatBot/tests/test_auth.py`); entry point trong `ChatBot/src/chatbot/__init__.py` |
| LLM và cấu hình Python | `ChatBot/src/chatbot/core/config.py` |
| Model và repository Python | `ChatBot/src/chatbot/core/db/models/chatbot.py`, `core/repositories/` (`knowledge_folder.py`, `knowledge_file.py`, `chat_session.py`, `chat_message.py`) |
| Schema ChatBot | `ChatBot/migrations/`, `ChatBot/alembic.ini`; Alembic chạy thủ công |
| Lưu file | `ChatBot/src/chatbot/service/storage/`, `service/knowledge_file.py`; test tại `ChatBot/tests/test_storage.py`, `test_knowledge_file.py` |
| Cắt văn bản (Chunking) | `ChatBot/src/chatbot/service/chunking.py`; test tại `ChatBot/tests/test_chunking.py` |
| Đọc nội dung file (Parser) | `ChatBot/src/chatbot/service/parser.py` (`pymupdf`, `python-docx`); test tại `ChatBot/tests/test_parser.py` |
| Embedding & Qdrant Vector Store | `ChatBot/src/chatbot/service/embedding.py`, `service/vector_store.py`; test tại `ChatBot/tests/test_embedding.py`, `test_vector_store.py` |
| Celery Worker (Indexing) | `ChatBot/src/chatbot/workers/celery_app.py`, `workers/tasks.py`, `service/service.py`, `service/prompt.py`; test tại `ChatBot/tests/test_worker.py`, `test_indexing.py` |
| RAG Q&A Service | `ChatBot/src/chatbot/service/service.py`, `service/prompt.py`; test tại `ChatBot/tests/test_rag.py` |
| Test folder CRUD | `ChatBot/tests/test_knowledge_folder.py` |

Giữ tên package Java hiện có (`Controler`, `Constain`, `DTO`, `Repository`, `Service`) khi sửa code lân cận; việc đổi tên là refactor riêng vì ảnh hưởng import và component scan.

## API và luồng hiện có

- Backend cổng 8080: `GET /health`; `POST /auth/register`; `POST /auth/login`; `GET /auth/verify`; `POST /auth/logout`. Trừ health, register, login, các request backend cần Bearer JWT. Đăng ký luôn cấp vai trò `USER`. Phản hồi nghiệp vụ theo `ApiResponse` (`code`, `result` hoặc `message`).
- Python cổng 8000: `GET /health` (công khai); `GET /auth/me`, `POST /chat` và nhóm `/folders` (đều yêu cầu Bearer JWT qua `get_current_user`). `api/auth.py` tự xác thực token giống backend: HS256 với `AUTH_JWT_SECRET_BASE64`, issuer `backend-chatbot`, bắt buộc `exp`/`sub`/`jti`, `jti` không nằm trong `revoked_tokens` và user còn tồn tại (lấy `username`). `GET /auth/me` trả về `id`, `username`, `roles` của user hiện tại. Route `/chat` với `message` bắt buộc, `reasoning` tùy chọn, gọi `get_chat_llm()` (ưu tiên `get_gemini_llm_with_fallbacks()` khi có `GEMINI_API_KEY`, fallback qua các model Gemini rồi về Ollama local `qwen3-vi:latest`; nếu không có `GEMINI_API_KEY` thì gọi thẳng Ollama local), trả `reply` và tên `model` thực tế đã phản hồi, bỏ phần `<think>...</think>` nếu có; route này chưa dùng lịch sử chat, file hoặc RAG.
- CRUD folder (`api/knowledge_folder.py`): `POST /folders` (201, chống trùng tên không phân biệt hoa thường theo user -> 409), `GET /folders` (200, hỗ trợ `limit`, `offset`, `search` và trả `total`), `GET /folders/{folder_id}` (200/404), `PATCH /folders/{folder_id}` (200/400/404/409, hỗ trợ xóa mô tả bằng `description: null`), `DELETE /folders/{folder_id}` (204/404/502, xóa theo thứ tự: toàn bộ object file trong folder trên R2 -> vector của folder trên Qdrant -> folder và cascade files trong DB qua `service/knowledge_folder.py`). Mọi thao tác đều giới hạn theo `current_user.id` và commit/rollback rõ ràng ở tầng route.
- CRUD & Upload file (`api/knowledge_file.py`, `service/knowledge_file.py`): `POST /files/upload` (201, multipart `file` bắt buộc + `folder_id` tùy chọn; chỉ chấp nhận `.md`, `.pdf`, `.txt`, `.doc`, `.docx` và tối đa `MAX_UPLOAD_BYTES` = 5 MiB; bắt buộc dùng `R2Backend` — trả 503 nếu chưa cấu hình R2, lưu theo layout `<R2_PROJECT_PREFIX>/<username>/<stem>_<nonce><ext>`, mặc định `R2_PROJECT_PREFIX=chatbot`; kiểm tra folder thuộc user trước khi đẩy R2, lưu `knowledge_files` với `status=pending`, rollback và xóa object R2 nếu lỗi DB, sau đó đẩy job `index_knowledge_file.delay()` vào Redis queue `indexing`), `POST /files/{file_id}/reindex` (202, reset `status=pending` và đẩy lại job index), `GET /files` (200, lọc theo `folder_id`, `status`, `search`, phân trang `limit`/`offset` và trả `total`), `GET /files/{file_id}` (200/404), `GET /files/{file_id}/download-url` (200, presigned URL R2), `GET /files/{file_id}/download` (200, tải bytes trực tiếp), `PATCH /files/{file_id}` (200/400/404, đổi `name` và/hoặc chuyển `folder_id`, tự đồng bộ `folder_id` lên Qdrant nếu file đã index), `DELETE /files/{file_id}` (204/404/502, xóa theo thứ tự: object trên R2 -> vector trên Qdrant -> metadata DB). Mọi thao tác đều giới hạn theo `current_user.id`.
- Phiên chat & RAG Q&A (`api/chat_session.py`, `service/service.py`): `POST /sessions` (201), `GET /sessions` (200), `GET /sessions/{session_id}` (200/404), `PATCH /sessions/{session_id}` (200/400/404), `DELETE /sessions/{session_id}` (204/404), `GET /sessions/{session_id}/messages` (200/404), `POST /sessions/{session_id}/ask` (200/404/502), `POST /sessions/{session_id}/ask/stream` (SSE `text/event-stream`: `meta` -> `token` -> `done` / `error`). Luồng `/ask` và `/ask/stream`: lấy phạm vi `folder_ids`/`file_ids` (rỗng -> tìm toàn bộ tài liệu user) + 10 tin nhắn gần nhất + `_metadata["summary"]` của các file trong phạm vi -> gọi `rewrite_question()` (dùng summaries + 1 tin nhắn gần nhất) -> embed & `QdrantVectorStore.hybrid_search()` (Dense + BM25 RRF) -> ghép prompt tiếng Anh kèm summaries + đoạn trích (không đánh số citation) -> gọi `get_chat_llm()` (có lọc `<think>...</think>` cả khi streaming) -> lưu cặp tin nhắn `user`/`assistant` (kèm `sources` JSONB) và tự đặt `title` nếu trống.
- `get_gemini_llm()`, `get_gemini_llm_with_fallbacks()` và `get_chat_llm()` nằm trong `core/config.py`. Fallback thử các model Gemini cấu hình rồi Ollama. Cần `GEMINI_API_KEY` khi dùng Gemini; nếu bỏ trống sẽ rơi trực tiếp về Ollama local.
- `ObjectStorage` là facade async gọi backend đồng bộ qua thread. Mặc định chọn R2 khi đủ cấu hình, nếu không dùng đĩa local; khi đọc/xóa object cũ, chọn backend theo `storage_backend` đã lưu. R2 hỗ trợ presigned URL và multipart; local không hỗ trợ tải trực tiếp. Route `POST /files/upload` ép dùng `R2Backend` trực tiếp.

## Quyền sở hữu dữ liệu

- Hai service dùng chung database `chatbot`. Backend tạo `users`, `roles`, `user_role`, `revoked_tokens` bằng Flyway. Python chỉ tham chiếu `users` (`id`, `username`) và đọc `revoked_tokens` qua bảng tham chiếu `info={"external": True}`, không tạo, ghi hoặc migrate các bảng này.
- Python sở hữu `knowledge_folders`, `knowledge_files`, `chat_sessions`, `chat_messages`, `session_folders`, `session_files`. Alembic dùng bảng lịch sử `chatbot_alembic_version` riêng. Migration đầu tiên là `001_initial_schema.py`.
- Chạy backend/Flyway để tạo `users` trước khi chạy Alembic Python. Khi đổi model Python, tạo migration mới, kiểm tra SQL/schema được sinh ra và không đụng bảng backend. Không sửa migration đã áp dụng để thay schema đang chạy.
- Repository folder/file yêu cầu `user_id` cho đọc và ghi; kiểm tra folder thuộc cùng user khi tạo/chuyển file. Repository `flush` nhưng caller chịu trách nhiệm `commit`/`rollback`. Xóa metadata file không tự xóa object vật lý.

## Chạy và kiểm tra

Từ root, tạo `.env` dựa trên `.env.example` và đặt `POSTGRES_PASSWORD`, `AUTH_JWT_SECRET_BASE64`, `REDIS_PASSWORD`. Các giá trị R2/Gemini chỉ cần khi dùng dịch vụ đó. Nếu dùng storage local, xóa hoặc để trống **cả bốn** biến R2 mẫu; giá trị placeholder không rỗng sẽ khiến code chọn R2. Ollama chạy trên host với tên model khớp `OLLAMA_MODEL`.

```powershell
docker compose up --build -d
docker compose run --rm app /app/.venv/bin/alembic upgrade head
```

`GET http://localhost:8080/health` kiểm tra backend; `GET http://localhost:8000/health` kiểm tra Python. Health Python chỉ kiểm tra tiến trình HTTP, không xác nhận Ollama hay database. PostgreSQL, Redis, Qdrant (`6333`/`6334`) và Python chỉ publish trên localhost trong Compose; backend publish cổng 8080.

Service `redis` (`redis:7-alpine`) nhận `REDIS_PASSWORD` qua `environment` của container (giống `POSTGRES_PASSWORD`) rồi truyền vào `--requirepass` khi khởi động, bật AOF và lưu dữ liệu ở volume `redis_data`. `app` và `backend` nhận `REDIS_HOST=redis`, `REDIS_PORT=6379`, `REDIS_PASSWORD` và chờ Redis healthy, nhưng code hiện **chưa** dùng Redis (chưa có client/dependency Redis).

Service `qdrant` (`qdrant/qdrant:v1.20`) lưu dữ liệu ở volume `qdrant_data`, hỗ trợ `QDRANT_API_KEY` tùy chọn qua `QDRANT__SERVICE__API_KEY`. `app` và `worker` nhận `QDRANT_HOST=qdrant`, `QDRANT_PORT=6333`, `QDRANT_GRPC_PORT=6334`, `QDRANT_API_KEY`, `QDRANT_COLLECTION` và chờ Qdrant healthy. `service/vector_store.py` quản lý collection `knowledge_chunks` (dense vector `EMBEDDING_DIMENSION`, `Cosine`, 4 payload index: `user_id` với `is_tenant=True`, `folder_id`, `file_id`, và `content` full-text `MULTILINGUAL` bật native **BM25** cho `hybrid_search` RRF) và `service/embedding.py` tạo embedding qua Gemini API.

Service `worker` dùng chung image `./ChatBot` và biến môi trường (`x-chatbot-env`, gồm R2, DB, Redis, Qdrant, Gemini, Embedding) với `app`, chạy lệnh `celery -A chatbot.workers.celery_app:celery_app worker --loglevel=info -Q indexing --concurrency=2`. `workers/tasks.py` chạy `service/service.py` (`R2 -> parse_document (kèm preview 3 trang đầu) -> tóm tắt LLM dùng prompt tại service/prompt.py lưu vào _metadata["summary"] (best-effort) -> chunk_text -> EmbeddingService -> QdrantVectorStore`) và cập nhật `knowledge_files.status` (`processing` -> `ready`/`failed`). Lỗi parse vĩnh viễn ghi `failed` không retry; lỗi tạm thời cho Celery tự retry tối đa 3 lần.

Kiểm tra phù hợp với phần đã sửa:

```powershell
cd ChatBot
uv run python -m unittest discover -s tests
cd ..
cd BackendChatbot
mvn test
```

Test Python tập trung vào JWT auth (`test_auth.py`), chat fallback (`test_chat.py`), chat repository (`test_chat_repository.py`), RAG Q&A & sessions (`test_rag.py`), parser (`test_parser.py`), chunking (`test_chunking.py`), embedding (`test_embedding.py`), Qdrant vector store (`test_vector_store.py`), indexing pipeline (`test_indexing.py`), Celery worker (`test_worker.py`), folder CRUD (`test_knowledge_folder.py`), file CRUD & R2 upload (`test_knowledge_file.py`, dùng `TestClient` + mock, không cần DB/R2) và storage (`test_storage.py`). Trong sandbox Windows của agent, mọi test async (kể cả `asyncio.run`) bị treo do không tạo được socket nội bộ của event loop; cần chạy test ngoài sandbox. `mvn test` là lệnh kiểm tra Maven; hiện chưa thấy test Java trong source. Thay đổi API, schema hoặc luồng liên service cần kiểm tra thêm bằng Compose và endpoint liên quan. Không khẳng định test đã chạy nếu chưa thực thi.

## Quy trình khi agent sửa code

1. Xem `git status --short` trước, giữ nguyên thay đổi sẵn có của người dùng. Đọc cả file chưa được track nếu chúng thuộc chức năng đang làm; trạng thái working tree thay đổi theo thời gian.
2. Tìm trong source chính (`BackendChatbot/src`, `ChatBot/src`, migration, test) trước khi tin vào README. Tránh quét hoặc sửa `ChatBot_git_backup/` như source ứng dụng.
3. Giữ ranh giới Flyway/Alembic và quyền sở hữu theo `user_id`. Nếu thêm HTTP endpoint file/chat, xác định auth và cơ chế commit/rollback rõ ràng.
4. Khi thay đổi hành vi, cập nhật test có ý nghĩa, README liên quan và file này. Sửa phần mô tả trạng thái hiện có thay vì chỉ thêm ghi chú mới ở cuối; bỏ thông tin đã lỗi thời. Kiểm tra các lệnh ví dụ vẫn đúng.
5. Không đưa secret, token, dữ liệu người dùng hoặc nội dung `.env` vào source, test, log hay tài liệu.
