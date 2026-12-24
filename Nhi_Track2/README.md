# Track 2 · Bàn giao phần của Nhi

Gói Python 3.12 cho Dũng tích hợp vào Harness. Chỉ cần chép thư mục `nhi/` cùng cấp với mã gọi và giữ `rules.json` trong gói. Tệp kiểm thử, báo cáo, audit và đề Word dùng ngoại tuyến. Đây là một mô-đun của đội, chưa phải ZIP nộp BTC.

## Chạy trên máy phát triển

Từ thư mục đã giải nén, dùng môi trường Python 3.12 của nhóm. openpyxl cần cho XLSX và bộ test. Các chức năng khác dùng thư viện chuẩn.

```bash
python -m pip install -r requirements.txt
python -m unittest -v
python audit.py /duong/dan/toan_bo_de_bai.docx
```

Lệnh cuối đọc 106 đề từ bản Word đi kèm cuộc trò chuyện. Cột in ra lần lượt là nhóm, số dạng, số đề, số đề yêu cầu answer.json. Script đối chiếu nhận diện theo nội dung với nhãn đề, so danh sách đích và thử mẫu JSON tổng hợp hợp lệ về cấu trúc cùng mẫu thêm khóa sai. Không đưa bản Word vào container thi.

## Dũng · nối vào vòng lặp

```python
from nhi import system_prompt, model_policy
from nhi.check import validate

def messages_for(instruction):
    return [{"role": "system", "content": system_prompt(instruction)},
            {"role": "user", "content": instruction}]

model, options = model_policy("plan")
model_id = "vnptai-hackathon-2026/" + model
```

Truyền nguyên văn một instruction mỗi lượt. detect dùng dấu hiệu trong nội dung, không tra ID hay đáp án. Khi thiếu hoặc trùng dấu hiệu, dùng system_prompt(family="d1") với nhóm đã xác định để lập kế hoạch. Chỉ gọi validate với dạng đầy đủ được hỗ trợ, ví dụ family="d1.tra-cuu-doanh-so". Với dạng mới, trích yêu cầu trực tiếp, kiểm thủ công bằng script do agent viết và bổ sung test trước khi thêm vào rules.json.

Gợi ý điều phối dùng plan cho lập kế hoạch, conflict khi phụ lục mâu thuẫn, execute cho công cụ, verify khi đối chiếu, format cho định dạng. Đây là cấu hình đề xuất. Kiểm tra giá trị reasoning_effort và vị trí truyền enable_thinking với tài liệu API thực tế của đội trước khi bật. Module không gọi mạng, không dùng API key, không tự đổi model.

## Minh · kiểm tra trong môi trường có tệp

Gọi validate(instruction, output, source) trong tiến trình thấy được tệp của task. Nếu Harness chạy trên máy khác, dùng công cụ được phép để đọc bản sao đúng các tệp cần kiểm tra vào thư mục tạm riêng hoặc chạy validator trong môi trường đã tích hợp module. Đường dẫn mặc định là /app/output và /app/files. Chỉ dùng lệnh dưới nếu instruction.md thực sự có ở đường dẫn truyền vào.

```bash
python -m nhi prompt instruction.md
python -m nhi validate instruction.md --output /app/output --source /app/files
```

CLI trả mã 1 khi lỗi. Với API Python, bắt ValueError, OSError và lỗi đọc file ở vòng lặp. Gửi mô tả lỗi đã ẩn dữ liệu nhạy cảm cho bước sửa. Giữ lại trạng thái thao tác đã thành công, kiểm tra lại sau khi sửa. Không cho chạy lại toàn bộ hành động ghi.

## Thư · xác minh kết quả

- STRUCTURE_ONLY cho biết các kiểm tra cấu trúc đã qua. GUI_ONLY yêu cầu xác nhận lưu trên ứng dụng. Cả hai đều cần đối soát riêng với nghiệp vụ.
- JSON kiểm tra khóa, kiểu và một số quan hệ. Quy chế PDF thực tế quyết định danh sách mã hợp lệ và số tiền. Không mặc định bản ghi rỗng là đủ, hãy so tập ID với nguồn.
- CSV kiểm tra cột và một số trường. XLSX kiểm tra cấu trúc, một số vùng ngoài đích và giá trị tiền. Chưa kiểm mọi định dạng ô, chưa tính lại công thức, chưa xác nhận từng ô điểm được phép sửa. Thư mục chỉ được kiểm tra cơ bản, có so tên tệp cho han_che.
- Kiểm tra độc lập thông báo lưu, số thư, in_reply_to, trạng thái hệ thống và tính toàn vẹn nguồn. Với d1 mẫu, dùng dữ liệu từ trang và PDF thật, đối chiếu từng q1–q4, kiểm tra không có thay đổi nguồn. Không đọc bộ chấm trong lượt chạy.
- Giới hạn mỗi nhiệm vụ là 600 giây. Gợi ý giữ 60 giây cuối cho đối soát. Chỉ dùng gateway và các model được phép. Không đưa thông tin phiên hoặc dữ liệu cá nhân vào log.
