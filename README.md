# VNPT AI Hackathon 2026 – Track 2 (Team Harness)

Team Harness là agent Python dùng mô hình VNPT để thực hiện nhiệm vụ Track 2 trong môi trường Harbor. Agent có thể thao tác trên web và giao diện đồ họa, đọc tài liệu, xử lý bảng tính và kiểm tra tệp đầu ra.

**Bản sửa trên nền `20364c5` đã đạt 47/47 kiểm thử offline.** Đội vẫn cần chạy thử với API VNPT và Docker để đánh giá kết quả thực tế.

---

## 0. Bắt đầu nhanh sau khi clone từ GitHub (Mọi thành viên)

```bash
# 1. Tải dự án và mở thư mục gốc
git clone https://github.com/Dungbuicoder123/VNPT_AI.git
cd VNPT_AI

# 2. Chạy unit test offline (kiểm tra code lõi hoạt động trên mọi máy)
python3 -m unittest discover -s kit/team_harness/tests -v
python3 -m unittest discover -s Nhi_Track2 -v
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

### Chạy sáu bài mẫu D1–D6

Sau khi cài môi trường trên Linux x86_64 hoặc WSL và cấu hình `kit/.env.team`, chạy từ thư mục gốc với Docker đang hoạt động. Lệnh này sử dụng hạn mức API của đội.

```bash
cd kit
source .venv/bin/activate
export PYTHONPATH="$PWD"
job="examples_$(date +%Y%m%d_%H%M%S)"
track2 run -p tasks/examples --agent-import-path team_harness.agent:TeamAgent --job-name "$job" -n 2
python -m team_harness.qa report "jobs/$job" --kit "$PWD"
```

| Bài | Kiểm tra tự động trước khi kết thúc | Cần xác minh khi chấm thật |
|---|---|---|
| D1 | Khóa câu hỏi và kiểu dữ liệu | Kỳ ghi nhận, hoàn tiền, phân trang |
| D2 | Tên sheet và giá trị ngoài vùng được sửa | Các nhóm tra được và thứ tự số |
| D3 | Tiêu đề CSV, khóa, ngày và danh sách loại | Bảng mã, thứ tự và hiệu lực phiếu |
| D4 | Trường, ngày, số nguyên và dòng lặp | Đọc ảnh, cộng số lượng và tổng tiền |
| D5 | Khớp mã ứng viên, thời gian và ca chồng nhau | Tính hợp lệ của ca, tối ưu và thư đã gửi |
| D6 | Mã yêu cầu, trạng thái và lý do | Thay đổi thực trên đơn theo chính sách |

Các kiểm tra dựa vào mẫu câu trong đề. Kiểm thử offline dùng đầu ra mô phỏng. Chỉ kết luận đạt cả sáu khi bộ chấm trả điểm tối đa cho từng bài.

## 1. Hiện trạng dự án (Snapshot)

| Hạng mục | Trạng thái | Ghi chú |
|---|---|---|
| **Vai trò 1 – Harness & LLM Core** | Đã kiểm thử offline | Agent kiểm tra phản hồi cuối, giới hạn thời gian và ghi trạng thái khi gặp lỗi |
| **Vai trò 2 – Tools & Environment** | Đã thêm kiểm tra đầu ra trước khi kết thúc | `kit/team_harness/tools/` (web + chặn ghi, PDF/ảnh `image_url`, Excel, TCVN3/VNI/VISCII/VIQR, `validate_output`, **`gui_desktop` hỗ trợ cả `gui.local:8000` & X11 `DISPLAY=:99`**) |
| **Vai trò 3 – Prompt & Domain Logic** | **Hoàn thành v0.3.0** | Đã kiểm định & sửa lỗi `Nhi_Track2/`, tích hợp `Track2PromptProvider` (`prompts.py`) + `ValidateOutputTool` (`tools/validator.py`) vào `TeamAgent` |
| **Vai trò 4 – QA, Batch & Submit** | **Hoàn thành công cụ QA v0.4.0** *(chờ chạy Docker trên Linux/WSL)* | Đã dựng `kit/team_harness/qa/` (`audit`, `report`, `preflight`), `scripts/run_role4_wsl.sh`, pass toàn bộ unit test & audit toàn vẹn kit |

### Đọc trạng thái trong `trajectory.json`

| Trạng thái | Ý nghĩa |
|---|---|
| `completed` | Agent chấp nhận phản hồi cuối và đã qua bước kiểm tra tệp nếu có yêu cầu được nhận diện. Điểm bài thi do bộ chấm xác định. |
| `failed` | Có ngoại lệ chưa xử lý hoặc agent đã từ chối ba lần kết thúc trong cùng nhiệm vụ. Xem `summary` và các sự kiện `completion_rejected`. |
| `time_budget_reached` | Agent dừng do giới hạn thời gian. Mặc định mỗi nhiệm vụ có 550 giây. |
| `max_steps_reached` | Agent đã dùng hết số bước thực thi cho phép. |
| `cancelled` | Tác vụ bị hủy khi đang chạy. |

Khi đề bài nêu đường dẫn cụ thể như `/app/output/answer.json`, agent kiểm tra tệp có tồn tại, có dữ liệu và có đúng cấu trúc định dạng được hỗ trợ hay không. Ví dụ, JSON hợp lệ vẫn có thể chứa đáp án sai.

Nếu đề bài chỉ yêu cầu lưu trên GUI hoặc đường dẫn không khớp mẫu nhận diện, agent bỏ qua bước kiểm tra tệp tự động. Với các nhiệm vụ này, hãy đối chiếu trạng thái ứng dụng và kết quả chấm.

---

## 2. Cấu trúc thư mục (Chỉ cần biết những file này)

```text
vnpt_ai/
├── README.md                          # File này (cập nhật liên tục sau mỗi commit)
├── ke_hoach_doi_track2.docx           # Kế hoạch phân công 4 vai trò cố định
├── Thể lệ và nội quy cuộc thi.docx    # Nội quy bắt buộc của BTC
├── VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.0.pdf
├── scripts/
│   ├── install_wsl_on_d.ps1           # Tự động bật WSL2, tải Ubuntu 24.04 & cài Docker sang thẳng ổ D: (không tốn ổ C:)
│   ├── setup_ubuntu_docker.sh         # Bootstrap Docker Engine + Harbor 0.27.0 + track2 doctor bên trong WSL2
│   └── run_role4_wsl.sh               # Script tự động hóa Vai trò 4 trên Linux/WSL (setup/doctor/examples/batch/pack)
├── Nhi_Track2/                        # Tài liệu phân tích & bộ kiểm thử cục bộ của Vai trò 3 (đã sửa lỗi API/validator)
└── kit/                               # Starter kit của BTC (KHÔNG sửa track2.json & tasks/)
    ├── .env.team                      # Tự tạo trên máy, KHÔNG commit lên Git
    ├── track2.json                    # Cấu hình chuẩn BTC (KHÔNG SỬA)
    ├── tasks/examples/                # 6 task mẫu có bộ chấm để test
    ├── tasks/public/                  # 100 task vòng public
    └── team_harness/                  # Mã nguồn Harness của đội
        ├── __init__.py                # Export TeamAgent, __version__
        ├── agent.py                   # TeamAgent(BaseAgent) – vòng lặp lập kế hoạch & thực thi
        ├── config.py                  # Đọc VNPTAI_MODELS, giới hạn token/timeout/retry
        ├── llm_client.py              # AsyncOpenAI wrapper cho v-pro, v-swift, v-flash
        ├── context_manager.py         # Ước lượng token & rút gọn ngữ cảnh an toàn
        ├── trajectory.py              # Ghi trajectory.json atomic + tự động xóa API key
        ├── interfaces.py              # Điểm cắm cho Vai trò 2 (BaseTool) & Vai trò 3 (PromptProvider)
        ├── prompts.py                 # Track2PromptProvider & model_policy chuẩn API (Vai trò 3)
        ├── tools/                     # Bộ công cụ container (Vai trò 2 + 3)
        │   ├── __init__.py            # Export default_tools() nạp tự động trong TeamAgent
        │   ├── common.py              # Chạy Python trong container (zlib+b64) & gói image_url
        │   ├── web.py                 # WebRequestTool + cookie /app/.session + chặn ghi read-only
        │   ├── media.py               # ReadPDFTool & InspectImageTool (nén ảnh chuẩn image_url)
        │   ├── data.py                # InspectExcelTool & VietnameseEncodingTool (TCVN3/VNI/VISCII/VIQR/CP1258)
        │   ├── schedule.py            # Tối ưu lịch theo số người, tổng hạng và ưu tiên hòa
        │   ├── gui.py                 # DesktopGUITool (gui.local:8000 & X11 DISPLAY=:99, lưới tọa độ 100px, crop)
        │   └── validator.py           # ValidateOutputTool kiểm tra đầu ra trong container
        ├── qa/                        # Bộ công cụ QA, phân tích trajectory & preflight nộp bài (Vai trò 4)
        │   ├── __init__.py
        │   ├── __main__.py            # CLI: python -m team_harness.qa <audit|report|preflight>
        │   ├── audit.py               # Kiểm toàn vẹn kit, CHECKSUMS, bảo mật Git & tuân thủ tĩnh
        │   └── report.py              # Phân tích trajectory, điểm, db_diff, hạn mức 150M token & ZIP <=200MB
        └── tests/                     # Bộ unit test offline (không cần Harbor/API thật)
            ├── test_harness.py        # Test lõi Harness (Vai trò 1)
            ├── test_tools.py          # Test bộ công cụ & multimodal (Vai trò 2)
            ├── test_prompts.py        # Test PromptProvider, model_policy & ValidateOutputTool (Vai trò 3)
            ├── test_gui.py            # Test DesktopGUITool (HTTP gui.local & X11) trên 23/23 task GUI
            └── test_qa.py             # Test QA audit, trajectory analyzer, preflight & hồi quy d1 (Vai trò 4)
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

### Vai trò 2 – Tools & Environment Engineer *(Đã hoàn thành v0.2.0)*
- **Đã hoàn tất trong `kit/team_harness/tools/` và tự động nạp qua `default_tools()` trong `TeamAgent.__init__`:**
  1. `WebRequestTool` (`web_request` trong `tools/web.py`): gọi HTTP tới web nội bộ (`http://shop.local:8080`, `http://mail.local:8080`), tự động nạp cookie `/app/.session`, trích xuất HTML gọn nhẹ (text, links, forms).
  2. **Cơ chế chặn thao tác ghi/xóa web** (`has_web_write_intent` + `read_only` + `allow_write=True`): tự động chặn `POST`/`PUT`/`PATCH`/`DELETE` khi đề bài chỉ yêu cầu tra cứu.
  3. `ReadPDFTool` (`read_pdf`) & `InspectImageTool` (`inspect_image` trong `tools/media.py`): trích xuất văn bản PDF (tự render trang nếu PDF scan), nén & resize ảnh (mặc định cạnh dài ≤ 1280px, JPEG q=80) và đưa qua `TeamAgent` dưới dạng `role: "user"` `image_url` mà **không làm phình `trajectory.json`**.
  4. `InspectExcelTool` (`inspect_excel`) & `VietnameseEncodingTool` (`convert_vietnamese_encoding` trong `tools/data.py`): xem trước cấu trúc sheet/dòng/cột `.xlsx`/`.xls`/`.csv` và chuyển đổi bảng mã tiếng Việt cũ (`TCVN3/ABC`, `VNI-Windows`, `VIQR`, `Windows-1258`) sang `UTF-8`.
- **Việc duy trì:** Tinh chỉnh thêm parser hoặc hỗ trợ định dạng mới nếu Vai trò 4 phát hiện case đặc biệt khi chạy `track2` thật.

### Vai trò 3 – Prompt & Domain Logic Engineer *(Đã hoàn thành & tích hợp v0.3.0)*
- **Đã hoàn tất:**
  - Sửa các lỗi trong gói bàn giao `Nhi_Track2/` (`reasoning_effort="high"` không hợp lệ trên `v-pro` -> `"xhigh"`, fallback an toàn cho đề mới Vòng 2, sửa lỗi `merged_cells`, `data_only=True` với công thức, `_cells`, dòng trống Excel và mốc `24:00`).
  - Tạo `kit/team_harness/prompts.py` (`Track2PromptProvider` kế thừa `PromptProvider`) tổng quát theo nhóm khả năng môi trường (không hard-code task), tách riêng prompt cho Planner (`v-pro`) và Executor (`v-swift`), hướng dẫn đủ 7 công cụ và quy trình Desktop GUI `gui.local:8000`, gắn mặc định trong `TeamAgent.__init__`.
  - Tạo `kit/team_harness/tools/validator.py` (`ValidateOutputTool`) chạy kiểm tra `/app/output` ngay **bên trong container** qua `environment.exec`.

### Vai trò 4 – QA, Evaluation & Submission Lead *(Đã dựng bộ công cụ QA v0.4.0 – sẵn sàng chạy Linux/WSL)*
- **Đã hoàn tất (chạy được offline trên mọi máy):**
  - `python -m team_harness.qa audit` (từ thư mục `kit/`): kiểm tra toàn vẹn `track2.json`, `CHECKSUMS.json`, 106 thư mục task, file rác, bảo mật `.gitignore`/Git, tuân thủ tĩnh `AsyncOpenAI`/không gọi `docker`, và điều kiện môi trường máy.
  - `python -m team_harness.qa report <job_dir>`: phân tích `result.json`, `trajectory.json`, `db_diff.jsonl`, điểm chấm, phân loại lỗi gửi về Vai trò 1/2/3 và theo dõi hạn mức **150 triệu token**.
  - `python -m team_harness.qa preflight <batch_id>`: kiểm tra read-only điều kiện nộp bài (`track2.pack`, trùng lượt, thiếu trajectory, lộ API key, dung lượng ZIP ≤ 200 MB).
  - Script một lệnh cho Linux x86_64 / Windows WSL: `scripts/run_role4_wsl.sh`.
- **Nếu máy Windows ổ `C:` còn ít dung lượng (cài tự động toàn bộ WSL2 + Ubuntu 24.04 + Docker sang thẳng ổ `D:`):**
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\scripts\install_wsl_on_d.ps1
  ```
  *(Lần 1 tự bật WSL2 → khởi động lại Windows 1 lần → chạy lại đúng lệnh trên để tự động import `Ubuntu-Track2` vào `D:\WSL\Ubuntu-Track2`, cài Docker Engine, `harbor==0.27.0`, `track2` và chạy `track2 doctor`.)*
- **Chạy thực chiến trên máy Linux x86_64 hoặc Windows WSL (có Docker & `kit/.env.team`):**
  ```bash
  bash scripts/run_role4_wsl.sh setup
  bash scripts/run_role4_wsl.sh doctor
  bash scripts/run_role4_wsl.sh examples
  bash scripts/run_role4_wsl.sh batch b0001 4
  # Nếu bị gián đoạn:
  bash scripts/run_role4_wsl.sh resume b0001
  # Kiểm tra preflight & đóng gói (<= 200 MB):
  bash scripts/run_role4_wsl.sh pack b0001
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
python3 -m unittest discover -s kit/team_harness/tests -v
python3 -m unittest discover -s Nhi_Track2 -v
```

Trên Python 3.12, bộ Team Harness có 34 bài kiểm thử và `Nhi_Track2` có 13 bài. Cả hai lệnh đều phải kết thúc với `OK`. Nếu máy dùng lệnh `python` cho Python 3.12, thay `python3` bằng `python`.

**Quy trình Git cho cả đội:**
1. Luôn `git pull origin main` trước khi bắt đầu làm việc.
2. Trước khi `git commit`, chạy lại unit test ở trên và `git status` (đảm bảo không dính `.env.team` hay `api-keys.json`).
3. Cập nhật bảng **Hiện trạng (Mục 1)** và thêm 1 mục mới vào **Nhật ký tiến độ (Mục 6)** ngay trong commit đó để cả đội luôn biết dự án đang ở đâu.

---

## 6. Nhật ký tiến độ (Changelog – Cập nhật sau mỗi commit)

### Chưa phát hành – Kiểm tra hoàn thành nhiệm vụ

- Kiểm tra phản hồi GUI trước khi chạy validator. Không coi cuộn trang, lỗi công cụ hoặc hết lượt thử là bằng chứng cập nhật. Yêu cầu quan sát lại khi màn hình không đổi. Đây là kiểm tra sơ bộ, chưa xác minh trạng thái cơ sở dữ liệu.
- Nhận diện tên tệp có khoảng trắng và danh sách tệp cùng thư mục. Kiểm thử offline trên Python 3.12 đạt 43/43 bài lõi và 13/13 bài Nhi_Track2. Chưa đo điểm Harbor.

### Chưa phát hành – Sáu nhóm nhiệm vụ mẫu

- Bổ sung hướng dẫn theo nội dung đề và kiểm tra dữ liệu liên tệp trước khi chấp nhận kết quả.
- Thêm `optimize_schedule` cho tối đa 18 người, giới hạn 1–5 ca mỗi ngày và giới hạn tìm kiếm. Mô hình phải lọc ca theo quy chế trước khi gọi. Công cụ chỉ tính lịch, không gửi thư.
- Thêm kiểm thử lịch có ràng buộc và kiểm thử dữ liệu hợp lệ, sai cho sáu đề. Cài `openpyxl` để chạy phần Excel của kiểm thử offline.

### Chưa phát hành – Kiểm tra đầu ra và xử lý lỗi khi kết thúc

- `agent.py` yêu cầu mô hình thử lại khi phản hồi rỗng hoặc bị cắt, đồng thời ghi trạng thái khi tác vụ lỗi hoặc bị hủy.
- `tools/validator.py` trả về báo cáo ngắn cho bước kiểm tra tự động trước khi kết thúc.
- `llm_client.py` áp dụng thời gian còn lại cho cả lần gọi lại khi hết token suy luận.
- `context_manager.py` ước lượng lại số token sau khi rút gọn và loại bỏ các lượt cũ theo nhóm để giữ cặp gọi công cụ và kết quả.
- Bổ sung 7 kiểm thử offline và cập nhật bài kiểm thử D1 để kiểm tra riêng việc chặn POST và xác minh đầu ra.

### `[2026-12-26] v0.6.0 – Tối ưu lớn dựa trên phân tích 100 lượt b0006 (43,3 điểm → hướng tới b0007)`
- **Phân tích nguyên nhân mất điểm ở `b0006` (51/100 task chưa kịp hoàn tất):**
  1. `ReadPDFTool` cắt `stdout` ở 120K ký tự làm vỡ JSON của mọi PDF bản scan → model Vision không bao giờ nhận được ảnh PDF (hỏng ~15–20 task `d1/d3/d5/d6`).
  2. `DesktopGUITool` gửi sai tên trường JSON tới `http://gui.local:8000/v1/action` (`key` thay vì `keys: [...]`, `delta_y` thay vì `dy` + `x/y`, dư `button` ở `double_click`, dư `from_x/from_y` ở `drag`) gây 37 lỗi HTTP 400 ở 11 task HTTP GUI.
  3. `WebRequestTool` xóa thẻ `<script>` khiến ứng dụng SPA (`Đang tải ứng dụng…`) che mất `/assets/app.js` và API `/api/v1/...`, khiến agent tốn 15–35 bước đoán 404.
  4. `request_timeout_sec=120s` × `sdk_max_retries=2` làm 79 lượt gọi `v-swift` bị treo 120–360 giây/bước (lãng phí hơn 3 giờ và gây 8 `AgentTimeoutError` + 15 `time_budget_reached`).
  5. `max_steps=35` không có lời nhắc chốt bài gây 27 `max_steps_reached`; ảnh `image_url` cũ không được lược bỏ; `InspectExcelTool` thiếu fallback stdlib khi container không cài `openpyxl`; agent tạo file tạm vào `/app/files/` & `/app/output/`.
- **Đã sửa:**
  - `tools/media.py`: nâng `max_output_chars=4_000_000` khi đọc PDF scan, không bao giờ đổ base64 lỗi vào lịch sử.
  - `tools/gui.py`: sửa chính xác 100% schema `/v1/action` đã kiểm chứng trực tiếp trên image `track2-gui-desktop`, báo `ERROR:` rõ ràng khi HTTP ≥ 400.
  - `tools/web.py`: tự phát hiện web SPA và trích xuất `SPA_API_ENDPOINTS` từ bundle JS cùng origin.
  - `tools/data.py`: bổ sung bộ đọc `.xlsx` bằng Python stdlib (`zipfile + ElementTree`) khi container thiếu `openpyxl`.
  - `config.py`, `llm_client.py`, `agent.py`, `context_manager.py`, `prompts.py`: giảm timeout xuống `45s` kèm `deadline_monotonic`, nâng `max_steps=50` + cảnh báo chốt kết quả trước hạn, chỉ giữ 2 tin nhắn ảnh gần nhất, planner `reasoning_effort="low"`, nhắc lưu mọi file tạm vào `/tmp/` và cấm `curl -b /app/.session`.

### `[2026-12-24] v0.5.0 – Công cụ Desktop GUI chuyên dụng cho 23/100 task GUI`
- **Đã làm:**
  - Tạo `kit/team_harness/tools/gui.py` (`DesktopGUITool` – tên tool `gui_desktop`) tự động nhận diện và hỗ trợ cả 2 hạ tầng GUI của Track 2: dịch vụ HTTP `http://gui.local:8000` (kèm `/app/.gui_token`, 1280×720) và màn hình ảo X11 `DISPLAY=:99` (`xdotool` + `import`, 1280×800).
  - Bổ sung vẽ lưới tọa độ 100px giúp click chính xác, chế độ `crop` phóng to vùng ảnh mờ/dấu đỏ/chữ nhỏ, gõ UTF-8 có dấu kèm tùy chọn `clear_first`, và tự chụp ảnh xác nhận sau thao tác qua `image_url` (không làm phình `trajectory.json`, không lộ token).
  - Nâng cấp `Track2PromptProvider` (`prompts.py`) nhận diện đủ **23/23 task GUI** và bổ sung bộ kiểm thử `test_gui.py`.

### `[2026-12-24] v0.4.0 – Sửa lỗi & tích hợp Vai trò 3, sửa bug QA Vai trò 2 và hoàn thiện bộ công cụ Vai trò 4`
- **Đã làm:**
  - **Sửa lỗi & tích hợp Vai trò 3:** Sửa lỗi `reasoning_effort='high'` không hợp lệ trên V Pro trong `Nhi_Track2/nhi/__init__.py`, bổ sung fallback an toàn cho đề mới Vòng 2, sửa các lỗi kỹ thuật trong `Nhi_Track2/nhi/check.py` và `test_nhi.py`. Xây dựng `kit/team_harness/prompts.py` (`Track2PromptProvider`) tổng quát và `kit/team_harness/tools/validator.py` (`ValidateOutputTool`) chạy trong container, tích hợp mặc định vào `TeamAgent`.
  - **Sửa lỗi QA phát hiện ở Vai trò 2:** Sửa `has_web_write_intent()` trong `tools/web.py` để không nhận nhầm câu phủ định (`không tạo, sửa, hủy hay xóa`) trên task chỉ tra cứu `d1` và hỗ trợ đúng thao tác Desktop GUI `gui.local:8000`; sửa bảng mã chuẩn VNI-Windows, bổ sung đầy đủ chữ hoa TCVN3 và thêm VISCII trong `tools/data.py`.
  - **Hoàn thiện Vai trò 4:** Tạo gói `kit/team_harness/qa/` (`audit.py`, `report.py`, `__main__.py`), script `scripts/run_role4_wsl.sh`, cùng bộ test `test_prompts.py` và `test_qa.py`.
- **Chưa làm / Bước tiếp theo:**
  - Chạy `bash scripts/run_role4_wsl.sh setup && doctor && examples` trên máy Linux x86_64 hoặc Windows WSL đã cài Docker và có `kit/.env.team` để đo điểm thật trên 6 task mẫu và tinh chỉnh thực tế (đặc biệt nhóm 23 task GUI `gui.local:8000`) trước khi chạy batch 100 task public.

### `[2026-12-23] v0.2.0 – Bộ công cụ chuyên biệt cho Container (Vai trò 2)`
- **Đã làm:**
  - Tạo gói `kit/team_harness/tools/` gồm `common.py`, `web.py`, `media.py`, `data.py`, `__init__.py` với 5 công cụ mới (`web_request`, `read_pdf`, `inspect_image`, `inspect_excel`, `convert_vietnamese_encoding`) cùng `run_shell`.
  - Tích hợp `default_tools()`, cơ chế tự động chặn ghi web khi đề bài chỉ tra cứu (`has_web_write_intent`), và cơ chế gỡ gói `image_url` vào `TeamAgent` (`kit/team_harness/agent.py`) giúp model nhìn ảnh trực tiếp mà `trajectory.json` vẫn gọn nhẹ.
  - Bổ sung `kit/team_harness/tests/test_tools.py` (nâng tổng số unit test offline lên 11/11 đạt).
- **Chưa làm / Bước tiếp theo:**
  - Vai trò 3 nâng cấp `PromptProvider` trong `kit/team_harness/prompts.py` để tận dụng tối đa các tool mới.
  - Vai trò 4 chạy `track2 doctor` và test 6 task mẫu `d1`–`d6` trên Linux/WSL.

### `[2026-12-23] v0.1.0 – Khởi tạo lõi Harness (Vai trò 1)`
- **Đã làm:**
  - Tạo gói `kit/team_harness/` gồm `agent.py`, `config.py`, `llm_client.py`, `context_manager.py`, `trajectory.py`, `interfaces.py`.
  - Bổ sung bộ unit test offline `kit/team_harness/tests/test_harness.py` (5/5 test đạt).
  - Tạo file `README.md` chuẩn làm tài liệu đồng bộ cho cả đội.
- **Chưa làm / Bước tiếp theo:**
  - Vai trò 4 cài `.venv` trên Linux/WSL, chạy `track2 doctor` và test `TeamAgent` trên `d1.tra-cuu-doanh-so.s0001`.
  - Vai trò 2 & 3 mở rộng công cụ chuyên biệt (`tools/`) và prompt tổng quát (`PromptProvider`) cho 6 nhóm bài `d1`–`d6`.
