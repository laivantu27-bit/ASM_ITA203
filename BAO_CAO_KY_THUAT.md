# BÁO CÁO KỸ THUẬT ASSIGNMENT
**Môn học:** Phát triển ứng dụng AI với Python  
**Đề tài:** Xây dựng hệ thống hỗ trợ phân loại và đánh giá đơn hàng tự động (*Smart Order Desk – MẶC*)  
**Sinh viên thực hiện:** *[Điền Họ và tên – MSSV]*  
**Giảng viên hướng dẫn:** *[Điền tên Giảng viên]*  
**Link triển khai (Vercel):** *[Điền link https://....vercel.app sau khi deploy]*  

---

## 1. Mục tiêu bài toán & Kiến trúc tổng quan
Hệ thống **MẶC – Smart Order Desk** được xây dựng nhằm quản lý đơn hàng thông minh, kết hợp giữa:
1. **Web Server-Side Rendering & REST API (FastAPI + Jinja2):** Cho phép khách hàng xem sản phẩm, thêm vào giỏ hàng, đặt hàng/thanh toán giả lập (sandbox) và cho phép quản trị viên thực hiện đầy đủ CRUD đơn hàng, sản phẩm.
2. **Mô hình Machine Learning (scikit-learn):** Tự động phân loại mức độ ưu tiên đơn hàng (`High`, `Medium`, `Low`) dựa trên mô tả đơn hàng (`product_description`).
3. **LLM & Background Tasks (OpenAI API + FastAPI `BackgroundTasks`):** Tự động soạn thảo email phản hồi cho các đơn hàng có mức ưu tiên `High` và lưu kết quả vào bảng `order_logs` (và hỗ trợ gửi Gmail xác nhận khi thanh toán sandbox thành công).
4. **Triển khai Serverless (Vercel + Supabase PostgreSQL):** Kết nối cơ sở dữ liệu qua Supavisor (cổng `6543`) và cấu hình bảo mật qua biến môi trường.

### Sơ đồ kiến trúc
```
[Client / Browser]
      │
      ▼
[FastAPI Application (app/main.py) trên Vercel Serverless]
  ├── SSR Pages (Jinja2): /, /cart, /checkout, /login, /admin, /orders/*
  ├── REST API (/api/orders, /api/products, /api/classify) — bảo vệ bằng X-API-Key
  ├── ML Module (app/classifier.py): load app/model/order_priority.pkl (TfidfVectorizer + LogisticRegression)
  ├── BackgroundTasks + LLM (app/llm.py): gọi OpenAI API soạn email cho đơn High -> lưu OrderLog
  └── Mailer (app/mailer.py): gửi Gmail SMTP khi xác nhận thanh toán sandbox
      │
      ▼
[Supabase PostgreSQL (Supavisor Transaction Pooler - Port 6543)]
```

---

## 2. Thiết kế cơ sở dữ liệu (SQLAlchemy)
Cơ sở dữ liệu gồm 4 bảng chính trong [app/models.py](app/models.py):
1. **`orders`**: Lưu thông tin đơn hàng (`order_id`, `customer_name`, `customer_email`, `customer_phone`, `shipping_address`, `product_description`, `total_vnd`, `priority`, `status`, `payment_status`, `created_at`, `updated_at`). Có `CheckConstraint` ràng buộc giá trị hợp lệ cho `priority` (`High`/`Medium`/`Low`), `status` và `payment_status`.
2. **`products`**: Quản lý danh mục sản phẩm (`product_id`, `name`, `category`, `description`, `price_vnd`, `stock`, `color`, `image_url`, `active`).
3. **`order_items`**: Chi tiết từng sản phẩm trong đơn hàng, liên kết khóa ngoại tới `orders` và `products`.
4. **`order_logs`**: Lưu lịch sử soạn thảo và gửi email (`log_id`, `order_id`, `status` [`Pending`/`Drafted`/`Sending`/`Sent`/`Failed`/`Skipped`], `recipient_email`, `email_body`, `error_message`, `sent_at`, `created_at`).

---

## 3. Chi tiết các Module chức năng

### Module 1: Quản lý đơn hàng (CRUD & Async)
* **Giao diện Web (SSR):** `/admin` (danh sách đơn hàng kèm trạng thái `OrderLogs`), `/orders/new` (tạo đơn), `/orders/{order_id}/edit` (cập nhật), `/orders/{order_id}/delete` (xóa).
* **REST API:** `GET /api/orders`, `POST /api/orders`, `GET /api/orders/{order_id}`, `PUT /api/orders/{order_id}`, `DELETE /api/orders/{order_id}`.
* **Xử lý bất đồng bộ (Async):** Endpoint `/health` và `/api/classify` sử dụng `async def` kết hợp `run_in_threadpool` để chạy tác vụ suy luận ML mà không chặn event loop của FastAPI.

### Module 2: Mô hình AI phân loại đơn hàng
* **Dữ liệu huấn luyện:** [data/training_orders.csv](data/training_orders.csv) gồm 36 mẫu mô tả đơn hàng thuộc 3 nhãn `High`, `Medium`, `Low`.
* **Tiền xử lý & Huấn luyện ([train_model.py](train_model.py)):**
  * Vector hóa văn bản `product_description` bằng `TfidfVectorizer(ngram_range=(1, 2), lowercase=True, strip_accents="unicode")`.
  * Phân loại bằng `LogisticRegression(max_iter=1000, class_weight="balanced")` đóng gói trong `sklearn.pipeline.Pipeline`.
  * Xuất mô hình ra file [app/model/order_priority.pkl](app/model/order_priority.pkl) bằng `joblib.dump`.
* **Tích hợp ([app/classifier.py](app/classifier.py)):** Load model từ `.pkl` một lần và cache bằng `@lru_cache(maxsize=1)`.

### Module 3: Tự động soạn thảo phản hồi (OpenAI API & BackgroundTasks)
* Khi đơn hàng có `priority == "High"` được tạo qua `/orders` hoặc `POST /api/orders`, hệ thống tạo bản ghi `OrderLog` trạng thái `Pending` và đẩy tác vụ `_draft_order_email_task` vào `BackgroundTasks` để gọi **OpenAI API** (`gpt-4o-mini` qua `app/llm.py`), lưu nội dung vào `email_body` với trạng thái `Drafted`.
* Khi khách hàng xác nhận thanh toán sandbox (`POST /checkout/{order_id}/sandbox/confirm`) cho đơn `High`, `BackgroundTasks` sẽ gọi `_send_order_email_task` để soạn nội dung xác nhận thanh toán bằng OpenAI API và gửi email qua Gmail SMTP (`app/mailer.py`), cập nhật `OrderLog` thành `Sent`.

### Module 4: Bảo mật & Triển khai (Vercel + Supabase)
* **Bảo mật:**
  * Toàn bộ `/api/*` yêu cầu header `X-API-Key` (`require_api_key` dùng `hmac.compare_digest`).
  * Khu vực quản trị `/admin` và `/orders/*` yêu cầu đăng nhập qua `/login` (lưu session cookie với `SessionMiddleware`, `https_only=True` trên Vercel).
  * `vercel.json` bổ sung các HTTP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`).
* **Kết nối Supabase trên Vercel ([app/database.py](app/database.py)):**
  * Sử dụng `DATABASE_URL` qua **Supavisor Transaction Pooler (cổng 6543)**.
  * Tắt prepared statement (`prepare_threshold=None`) và dùng `NullPool` khi chạy trên môi trường serverless (`VERCEL=1`).

---

## 4. Kết quả kiểm thử & Bằng chứng triển khai
*(Sinh viên chèn ảnh chụp màn hình vào đây trước khi xuất/nộp bản `.docx` gốc)*
1. Ảnh chụp kết quả chạy unit test (`python -m unittest discover -s tests -v`).
2. Ảnh chụp giao diện trang chủ `/`, trang quản lý `/admin` và nội dung email trong `OrderLogs`.
3. Ảnh chụp Swagger `/docs` test `POST /api/orders` với `X-API-Key`.
4. Ảnh chụp cấu hình Environment Variables trên Vercel Dashboard và bảng dữ liệu trên Supabase.
