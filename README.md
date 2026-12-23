# VNPT AI Hackathon 2026 – Track 2 (Team Harness)

> **Tài liệu sống của đội (Living README):** Mỗi thành viên vào dự án chỉ cần đọc file này để nắm ngay hiện trạng, kiến trúc và việc cần làm của vai trò mình mà **không cần đọc toàn bộ mã nguồn**.  
> **Quy ước Git:** Sau mỗi lần commit quan trọng, cập nhật bảng **Hiện trạng** và mục **Nhật ký tiến độ (Changelog)** ở cuối file này.

---

## 0. Bắt đầu nhanh sau khi clone từ GitHub (Mọi thành viên)

```bash
# 1. Clone repo và đi vào thư mục kit
git clone https://github.com/Dungbuicoder123/VNPT_AI.git
cd VNPT_AI

# 2. Chạy unit test offline (kiểm tra code lõi hoạt động trên mọi máy)
python -m unittest discover -s kit/team_harness/tests -v
```

Nếu bạn chạy `track2` thật với Docker (bắt buộc trên **Linux x86_64** hoặc **Windows WSL**, Python ≥ 3.12):
```bash
cd kit
python3 -m venv .venv
source .venv/bin/activate
pip install .
```
Sau đó tự tạo file `kit/.env.team` (lấy thông tin key từ trưởng nhóm, **không commit file này lên Git**):
```env
VNPTAI_API_KEY=<key của đội>
VNPTAI_BASE_URL=https://api.genai.vnpt.vn/llm/v1
VNPTAI_MODELS=vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro
```

---

## 1. Hiện trạng dự án (Snapshot)

| Hạng mục | Trạng thái | Ghi chú |
|---|---|---|
| **Vai trò 1 – Harness & LLM Core** | **Hoàn thành v0.1.0** | Đã dựng xong `kit/team_harness/`, pass 5/5 unit test offline |
| **Vai trò 2 – Tools & Environment** | Chưa bắt đầu | Đã có sẵn `DefaultShellTool` + `ToolRegistry` để cắm thêm tool |
| **Vai trò 3 – Prompt & Domain Logic** | Chưa bắt đầu | Đã có sẵn `PromptProvider` để nâng cấp prompt tổng quát |
| **Vai trò 4 – QA, Batch & Submit** | Chưa bắt đầu | Chờ chạy `track2 doctor` & test 6 task mẫu trên Linux/WSL |

---

## 2. Cấu trúc thư mục (Chỉ cần biết những file này)

```text
vnpt_ai/
├── README.md                          # File này (cập nhật liên tục sau mỗi commit)
├── ke_hoach_doi_track2.docx           # Kế hoạch phân công 4 vai trò cố định
├── Thể lệ và nội quy cuộc thi.docx    # Nội quy bắt buộc của BTC
├── VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.0.pdf
└── kit/                               # Starter kit của BTC (KHÔNG sửa track2.json & tasks/)
    ├── .env.team                      # Tự tạo trên máy, KHÔNG commit lên Git
    ├── track2.json                    # Cấu hình chuẩn BTC (KHÔNG SỬA)
    ├── tasks/examples/                # 6 task mẫu có bộ chấm để test
    ├── tasks/public/                  # 100 task vòng public
    └── team_harness/                  # Mã nguồn Harness của đội (Vai trò 1 đã dựng)
        ├── __init__.py                # Export TeamAgent, __version__
        ├── agent.py                   # TeamAgent(BaseAgent) – vòng lặp lập kế hoạch & thực thi
        ├── config.py                  # Đọc VNPTAI_MODELS, giới hạn token/timeout/retry
        ├── llm_client.py              # AsyncOpenAI wrapper cho v-pro, v-swift, v-flash
        ├── context_manager.py         # Ước lượng token & rút gọn ngữ cảnh an toàn
        ├── trajectory.py              # Ghi trajectory.json atomic + tự động xóa API key
        ├── interfaces.py              # Điểm cắm cho Vai trò 2 (BaseTool) & Vai trò 3 (PromptProvider)
        └── tests/test_harness.py      # Bộ unit test offline (không cần Harbor/API thật)
```

---

## 3. Việc cần làm tiếp theo cho từng vai trò

### Vai trò 1 – Harness & LLM Architect *(Đã hoàn thành lõi v0.1.0)*
- Đã hoàn tất:
  - `TeamAgent` kế thừa `BaseAgent` của Harbor `0.27.0` với `MODEL_CONNECTION = Terminus2.MODEL_CONNECTION` và `capabilities = AgentCapabilities(base_url=True)`.
  - `VNPTLLMClient` dùng `AsyncOpenAI` (`stream=False`), tự chọn đúng tham số suy luận (`reasoning_effort` cho `v-pro`, `extra_body.chat_template_kwargs.enable_thinking` cho `v-swift`/`v-flash`), tự ép `max_tokens >= 8192` khi bật suy luận, tự phục hồi khi `finish_reason="length"`, fallback model và giữ nguyên lỗi hạ tầng (`ServiceUnavailableError`, `InternalServerError`, `APIConnectionError`, `RateLimitError`) để `track2 batch` tự retry.
  - `ContextManager` tự động rút gọn lịch sử trước khi chạm ngưỡng 64K/128K token mà vẫn giữ nguyên `system` message và cặp `assistant(tool_calls)` ↔ `tool(tool_call_id)`.
  - `TrajectoryRecorder` ghi `agent/trajectory.json` theo kiểu atomic sau **mỗi bước** (kèm `response_id`) và **tự động ẩn (redact) `VNPTAI_API_KEY`**.
- Việc duy trì: Hỗ trợ tối ưu model routing (`v-pro` / `v-swift` / `v-flash`) theo báo cáo lỗi từ Vai trò 4.

### Vai trò 2 – Tools & Environment Engineer *(Cần làm ngay)*
- **Làm ở đâu:** Tạo thư mục `kit/team_harness/tools/` chứa các class kế thừa `BaseTool` (xem `kit/team_harness/interfaces.py`), sau đó đăng ký vào `ToolRegistry` mặc định trong `TeamAgent.__init__` (file `kit/team_harness/agent.py`) để lệnh `track2` tự động nạp.
- **Các tool nên bổ sung:**
  1. Helper HTTP/HTML cho web nội bộ (`http://shop.local:8080`, `http://mail.local:8080`) dùng cookie `/app/.session`.
  2. Helper đọc PDF & mã hóa ảnh base64 chuẩn `image_url` (cho `d4`, `d5`, giảm kích thước ảnh trước khi gửi để tiết kiệm token).
  3. Helper xử lý Excel (`d2`) và chuyển đổi bảng mã tiếng Việt cũ (`d3`).
  4. Cơ chế chặn thao tác ghi/xóa trên web khi đề bài chỉ yêu cầu tra cứu.

### Vai trò 3 – Prompt & Domain Logic Engineer *(Cần làm ngay)*
- **Làm ở đâu:** Tạo file `kit/team_harness/prompts.py` kế thừa `PromptProvider` (trong `kit/team_harness/interfaces.py`) để ghi đè `planner_system_prompt()` và `executor_system_prompt()`, rồi gán làm mặc định trong `TeamAgent.__init__` (`kit/team_harness/agent.py`).
- **Cần tập trung:**
  1. Tối ưu prompt **tổng quát** (nhắc agent đọc kỹ PDF quy ước/chính sách trước khi tính, viết script Python kiểm chứng, kiểm tra định dạng `/app/output/answer.json` / `.csv` / `.xlsx` trước khi dừng).
  2. Xử lý tổng quát các tình huống biên: thiếu dữ liệu (`KHONG_DU_DU_LIEU`), làm tròn/định dạng ngày `YYYY-MM-DD`, không sửa file gốc trong `/app/files/`.

### Vai trò 4 – QA, Evaluation & Submission Lead *(Cần làm ngay)*
1. Trên môi trường **Linux x86_64 hoặc Windows WSL**, cài đặt kit:
   ```bash
   cd kit
   python3 -m venv .venv
   source .venv/bin/activate
   pip install .
   ```
2. Tạo file `kit/.env.team` (không commit lên Git):
   ```env
   VNPTAI_API_KEY=<key của đội>
   VNPTAI_BASE_URL=https://api.genai.vnpt.vn/llm/v1
   VNPTAI_MODELS=vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro
   ```
3. Kiểm tra máy & gateway:
   ```bash
   track2 doctor
   ```
4. Chạy thử trên task mẫu `d1` (so sánh với `oracle`):
   ```bash
   track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 -a oracle
   track2 run -p tasks/examples/d1.tra-cuu-doanh-so.s0001 --agent-import-path team_harness.agent:TeamAgent
   ```
5. Khi 6 task mẫu ổn định, chạy batch 100 task public và đóng gói nộp bài:
   ```bash
   track2 batch run --batch-id b0001 --agent-import-path team_harness.agent:TeamAgent -n 4
   # Nếu bị gián đoạn giữa chừng:
   track2 batch resume b0001
   # Đóng gói (<= 200 MB):
   track2 submit pack b0001
   ```

---

## 4. Quy tắc BẮT BUỘC (Tuyệt đối không vi phạm)

1. **Chỉ dùng 3 model của BTC** (`v-pro`, `v-swift`, `v-flash`) đi qua gateway bằng `VNPTAI_API_KEY`. Không gọi model ngoài.
2. **Không commit `.env.team`, `api-keys.json` hay ghi cứng API key** vào mã nguồn/log.
3. **Không sửa `kit/track2.json`, `kit/CHECKSUMS.json`, hoặc bất kỳ file nào trong `kit/tasks/`** (sai checksum = 0 điểm).
4. **Không truy cập `/tests`** trong mã nguồn harness và **không cài sẵn (hard-code) lời giải cho từng task cụ thể** (vi phạm sẽ bị loại).
5. **Chỉ tương tác với container qua `environment.exec(...)` / `upload_file` / `download_file`**; không gọi `docker`, không đọc file host, không dùng `OpenAI` đồng bộ (phải dùng `AsyncOpenAI`).

---

## 5. Cách chạy Unit Test & Quy trình cập nhật sau mỗi commit

Từ thư mục gốc `VNPT_AI/`:
```bash
python -m unittest discover -s kit/team_harness/tests -v
```

**Quy trình Git cho cả đội:**
1. Luôn `git pull origin main` trước khi bắt đầu làm việc.
2. Trước khi `git commit`, chạy lại unit test ở trên và `git status` (đảm bảo không dính `.env.team` hay `api-keys.json`).
3. Cập nhật bảng **Hiện trạng (Mục 1)** và thêm 1 mục mới vào **Nhật ký tiến độ (Mục 6)** ngay trong commit đó để cả đội luôn biết dự án đang ở đâu.

---

## 6. Nhật ký tiến độ (Changelog – Cập nhật sau mỗi commit)

### `[2026-12-23] v0.1.0 – Khởi tạo lõi Harness (Vai trò 1)`
- **Đã làm:**
  - Tạo gói `kit/team_harness/` gồm `agent.py`, `config.py`, `llm_client.py`, `context_manager.py`, `trajectory.py`, `interfaces.py`.
  - Bổ sung bộ unit test offline `kit/team_harness/tests/test_harness.py` (5/5 test đạt).
  - Tạo file `README.md` chuẩn làm tài liệu đồng bộ cho cả đội.
- **Chưa làm / Bước tiếp theo:**
  - Vai trò 4 cài `.venv` trên Linux/WSL, chạy `track2 doctor` và test `TeamAgent` trên `d1.tra-cuu-doanh-so.s0001`.
  - Vai trò 2 & 3 mở rộng công cụ chuyên biệt (`tools/`) và prompt tổng quát (`PromptProvider`) cho 6 nhóm bài `d1`–`d6`.
