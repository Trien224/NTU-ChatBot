# Project Constitution — NTU-EduBot

Tài liệu này quy định các nguyên tắc bất biến của dự án **NTU-EduBot**. Mọi AI Agent phải đọc và tuân thủ tuyệt đối trước khi lập kế hoạch (Plan) hoặc chỉnh sửa mã nguồn (Implement).

## 1. Quy trình Spec-Driven Development (Bắt buộc)

- **Spec trước, Code sau:** Không tự ý thêm tính năng, đổi endpoint API hoặc thay đổi cấu trúc dữ liệu khi chưa cập nhật file đặc tả tương ứng trong thư mục `specs/`.
- **Duyệt kế hoạch trước khi sửa:** Với mọi tác vụ chạm vào từ 2 file trở lên, phải xuất ra danh sách file sẽ sửa và logic thay đổi để người dùng duyệt trước khi ghi đè code.
- **Không sửa ngoài phạm vi:** Chỉ chỉnh sửa đúng các file và hàm liên quan đến task hiện tại. Không tự ý refactor các module không liên quan.

## 2. Tech Stack & Ràng buộc Kiến trúc

- **Backend:** Python, MongoDB, Gemini API (RAG pipeline với **Local Hybrid Reranker** thuần Python: Cosine Similarity + Keyword boost, không phụ thuộc dịch vụ rerank bên ngoài).
  - Không tự ý thêm thư viện nặng vào `requirements.txt` khi chưa có sự đồng ý.
  - Mọi cấu hình nhạy cảm (API Key, MongoDB URI) phải đọc từ biến môi trường (`.env`) và khai báo mẫu trong `.env.example`. Không hardcode key vào mã nguồn.
- **Frontend:** Vanilla HTML, CSS, JavaScript (`index.html`, `admin.html`, `css/style.css`, `js/api.js`, `js/main.js`, `js/voice.js`, `js/admin.js`).
  - **Không** tự ý chuyển sang React, Vue, Tailwind hay các bundler (Webpack/Vite).
  - Tách biệt rõ trách nhiệm: mọi lời gọi `fetch` tới Backend phải đi qua `frontend/js/api.js`; không gọi trực tiếp API rải rác trong `main.js`, `voice.js` hay `admin.js`.
- **Phạm vi Workspace:** Bỏ qua hoàn toàn các thư mục không thuộc NTU-EduBot (nếu còn tồn tại như `Diamond3D`) và các thư mục dữ liệu tạm (`data_temp`, `data_storage`, `__pycache__`).

## 3. Chuẩn Mã nguồn & Xử lý lỗi

- **Python:** Tuân thủ PEP 8, sử dụng type hints cho tham số và giá trị trả về của hàm. Mọi lời gọi Gemini API hoặc truy vấn MongoDB phải có `try/except` và trả về mã lỗi HTTP rõ ràng.
- **JavaScript:** Sử dụng `async/await`, xử lý lỗi mạng/API nhất quán và hiển thị thông báo thân thiện cho người dùng trên UI (không chỉ `console.log`).
- **Tài liệu hóa:** Chỉ viết comment giải thích _tại sao_ (logic nghiệp vụ, điều kiện biên), không viết comment mô tả lại cú pháp hiển nhiên.

## 4. Kiểm thử & Đồng bộ (Definition of Done)

Một task chỉ được coi là hoàn thành khi đạt đủ 3 điều kiện:

1. Toàn bộ test liên quan (`test_ai_service*.py`, `test_api_layer*.py`, `test_rag_e2e*.py`) chạy **PASS**. Nếu thêm tính năng mới, phải bổ sung test case tương ứng.
2. Không phát sinh lỗi cú pháp hoặc lỗi console trên cả trang chat (`index.html`) và trang quản trị (`admin.html`).
3. Nhắc người dùng (hoặc tự chạy nếu được cấp quyền) lệnh `python scripts/dev/update_map_and_allcode.py` để đồng bộ lại `map.txt` và `allcode.txt`.
