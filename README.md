# AI Job Hunter

Trợ lý tìm việc cá nhân, Python 3.12. `main.py` lọc 18 tin giả mặc định hoặc nhập một file JSON ITviec do người dùng cung cấp. Cả hai chế độ đều ngoại tuyến, không tự tạo bảng, ghi tin hay kết nối Supabase.

## Chạy từ thư mục gốc

Nếu đã có `.venv`, bỏ qua bước tạo. Trên máy mới, kiểm tra phiên bản và tạo môi trường ảo một lần:

```sh
python3.12 --version
git --version
python3.12 -m venv .venv
```

Nếu `ensurepip` lỗi, có thể dùng `python3.12 -m venv --without-pip .venv` để chạy bản mẫu. Môi trường tạo theo cách này không có `pip`.

Mỗi khi mở terminal mới, kích hoạt môi trường cho phiên làm việc đó rồi chạy chương trình:

```sh
source .venv/bin/activate
python --version
python main.py
```

Dùng Python 3.12.x. `python main.py` lấy ngày hiện tại của máy, in lý do cho từng tin rồi đếm theo nhóm. Các tin có ngày đăng trong bộ mẫu đều từ tháng 5/2026. Để chạy lại với ngày đối chiếu cố định mà không thay đổi dữ liệu:

```sh
python main.py --as-of 2026-05-12
```

`deactivate` khôi phục môi trường terminal trước đó, không xóa `.venv`. Cũng có thể chạy trực tiếp `.venv/bin/python main.py` mà không cần kích hoạt.

## ITviec — nhập file ngoại tuyến

Chưa có quyền hoặc tài liệu xác nhận bot cá nhân được tự động tải danh sách và mô tả việc làm. [robots.txt](https://itviec.com/robots.txt) cho phép `/` trừ `/subscriptions/new`, nhưng không cấp quyền tái sử dụng nội dung. Khi khảo sát, trang chủ trả HTTP 403 và việc truy cập trực tiếp đã dừng. Xem [Điều 2.2](https://itviec.com/blog/terms-conditions-vn/) và [tích hợp API cho nhà tuyển dụng](https://itviec.com/blog/tinh-nang-thoa-thuan-su-dung-du-lieu-ca-nhan/). Chỉ nhập dữ liệu bạn được quyền dùng. Không giả định ITviec cung cấp file xuất theo định dạng dưới đây.

```sh
.venv/bin/python main.py --itviec-file tests/fixtures/itviec.json --as-of 2026-05-12
.venv/bin/python -m pytest -q tests/test_itviec.py
```

Với dữ liệu riêng, lưu một mảng JSON UTF-8 trong `private/itviec.json` rồi thay đường dẫn mẫu và bỏ `--as-of` để dùng ngày hiện tại. Ví dụ **giả** theo quy ước của dự án:

```json
[
  {"keyword": "AI", "source_job_id": "demo-001", "title": "AI Intern", "location": "Hanoi"}
]
```

- Bắt buộc: `source_job_id` ổn định do nguồn cấp và `title`. Giữ mã dạng chuỗi nếu có số 0 đầu. Không suy ID từ thứ tự, tên hoặc URL. Nguồn mặc định là `ITviec`, không chấp nhận nguồn khác.
- Tùy chọn: `keyword`, `company`, `location`, `url`, `description`, `salary`, `posted_at` (`YYYY-MM-DD`), `employment_level`. Thiếu dữ liệu thì bỏ trường hoặc dùng `null`. Chỉ nhận URL HTTPS có đường dẫn trên `itviec.com` hoặc `www.itviec.com`; chương trình không mở liên kết hay xác nhận tin còn hoạt động.
- `src/collectors/itviec.py` đọc file, gọi `parse_job` trong `src/models.py` để chuẩn hóa, báo số thứ tự bản ghi sai và giữ lần hợp lệ đầu tiên của từng ID qua các từ khóa. Bộ lọc nhận các tin duy nhất. Không có HTTP, tải JD, lưu database hoặc gọi AI. File lỗi không được thay thế bằng tin giả.
- Để quan sát một trang công khai bạn có quyền xem: Chrome trên macOS → `⌥⌘I` → **Elements**, dùng công cụ chọn phần tử để xem tiêu đề, công ty, địa điểm và thuộc tính `href` nếu có. Trong **Network → Doc**, xem mã trạng thái và `Content-Type` của tài liệu trình duyệt đã tải. Không phát lại yêu cầu, chia sẻ cookie hoặc dùng endpoint nội bộ. Dừng nếu bị chặn.

## Supabase PostgreSQL — thiết lập thủ công

Không cần làm các bước này để chạy bộ lọc hoặc kiểm thử giả. Không gửi mật khẩu, khóa, chuỗi kết nối hoặc ảnh chụp chứa bí mật vào chat.

### 1. Project và kết nối

1. Mở [Supabase Dashboard](https://supabase.com/dashboard), đăng ký hoặc đăng nhập. Chọn tổ chức → **New project**, đặt tên, chọn vùng gần nơi chạy bot. Lưu mật khẩu quản trị database bằng trình quản lý mật khẩu; không dùng mật khẩu này cho bot. Tài khoản quản trị Dashboard không phải tính năng Supabase Auth trong ứng dụng.
2. **Connect** cung cấp thông số kết nối PostgreSQL. Ưu tiên **Session pooler** (cổng 5432, hỗ trợ IPv4) hoặc **Direct connection** (thường cần IPv6). Không dùng Transaction pooler cổng 6543 cho cấu hình này.
3. **Project URL** là địa chỉ HTTPS của các API. **Settings → API Keys**: publishable (cũ: `anon`) dành cho client công khai, chịu phân quyền và RLS; secret (cũ: `service_role`) chỉ dùng phía máy chủ, có quyền vượt RLS. Python ở đây kết nối bằng giao thức PostgreSQL qua Psycopg, không cần Project URL hay API key, không dùng Auth, Storage, Realtime hoặc Edge Functions.

### 2. Xem xét schema trước khi chạy

PostgreSQL quản lý dữ liệu trong bảng. Mỗi dòng của `job_hunter.jobs` là một tin; mỗi cột là một thuộc tính. `job_id` là khóa chính (duy nhất, không NULL), tự tính từ nguồn viết thường và mã gốc, ví dụ `itviec:101`. Ràng buộc `UNIQUE` cấm lặp giá trị hoặc tổ hợp giá trị. Ở đây khóa chính đã chống trùng theo cặp nguồn/mã, không cần thêm chỉ mục trùng chức năng.

- Kiểm tra `sql/schema.sql`. Chỉ khi đồng ý, mở **SQL Editor → New query**, dán toàn bộ nội dung và chọn **Run** một lần trên project đã chọn. Script tạo role `job_hunter_bot` chưa có mật khẩu, schema riêng và bảng trong một giao dịch. Nếu tên đã tồn tại, dừng và kiểm tra thay vì xóa dữ liệu hoặc chạy lại từng đoạn.
- **Table Editor** → chọn schema `job_hunter` → `jobs` để xem các cột và dòng. Nếu schema riêng không hiện, dùng SQL Editor; không cần đưa schema vào danh sách Exposed schemas của Data API. Không lưu CV hoặc hồ sơ thật ở đây.
- `SELECT` đọc, `INSERT` thêm, `UPDATE` sửa. RLS (Row Level Security) kiểm soát quyền truy cập theo dòng, sau bước kiểm tra quyền schema/bảng. Policy chỉ dành cho `job_hunter_bot` vì mọi tin cùng thuộc một chủ. Bot không được xóa bảng, xóa dòng hoặc sửa khóa. Người quản trị/chủ bảng có thể vượt RLS; nhìn thấy dữ liệu trong Dashboard không chứng minh người ngoài cũng thấy được.

Sau khi tạo bảng, có thể tự chạy các truy vấn **chỉ đọc** trong SQL Editor:

```sql
select job_id, processing_status, notification_status, user_status
from job_hunter.jobs limit 10;

select relrowsecurity from pg_class where oid = 'job_hunter.jobs'::regclass;
select policyname, roles from pg_policies
where schemaname = 'job_hunter' and tablename = 'jobs';

select rolname, has_schema_privilege(rolname, 'job_hunter', 'usage') as schema_access,
       has_table_privilege(rolname, 'job_hunter.jobs', 'select') as can_read,
       has_table_privilege(rolname, 'job_hunter.jobs', 'delete') as can_delete
from pg_roles where rolname in ('anon', 'authenticated', 'job_hunter_bot');
```

Kỳ vọng RLS bật, chỉ có policy cho bot; `anon` và `authenticated` không có quyền trên schema/bảng này. Chỉ bot có quyền đọc trong ba role trên, không role nào được xóa.

### 3. Đặt mật khẩu riêng và cấu hình local

Dùng `psql` trên máy tin cậy (không phải SQL Editor) với thông số quản trị trong **Connect → Session pooler**. Thay host và project ref bằng giá trị Dashboard. Lệnh `-W` hỏi mật khẩu quản trị trong terminal, không điền mật khẩu trên dòng lệnh. Dùng bản `psql` có libpq hỗ trợ `sslrootcert=system` (16 trở lên) hoặc chỉ định file CA tin cậy.

```sh
psql -W 'host=POOLER_HOST port=5432 dbname=postgres user=postgres.PROJECT_REF sslmode=verify-full sslrootcert=system'
```

Trong `psql`, chạy `\password job_hunter_bot`, nhập mật khẩu **riêng của bot** hai lần rồi `\q`. Không ghi mật khẩu trong lịch sử SQL Editor. Nếu chưa có `psql` hoặc chưa xác minh được chứng chỉ, dừng bước kết nối, không hạ mức kiểm tra TLS.

Từ thư mục gốc, chỉ tạo `.env` nếu chưa tồn tại:

```sh
(umask 077; test -e .env || cp .env.example .env)
```

Mở `.env` trong trình soạn thảo, không dán bí mật vào terminal. Điền `SUPABASE_DB_HOST` (chỉ hostname), `SUPABASE_DB_USER` và `SUPABASE_DB_PASSWORD` theo mẫu. Session pooler dùng `job_hunter_bot.PROJECT_REF`. Direct dùng `db.PROJECT_REF.supabase.co`, user `job_hunter_bot`. Cả hai dùng `verify-full`.

Trên máy mới, tải chứng chỉ CA của project từ **Database Settings → SSL Configuration** trong Dashboard, lưu thành `private/supabase-ca.crt` (không đưa vào Git). Session pooler ưu tiên tệp này, chỉ dùng kho CA hệ thống khi tệp không tồn tại. Direct luôn cần tệp này. Nếu máy báo lỗi chứng chỉ, kiểm tra hostname và CA theo [hướng dẫn Supabase](https://supabase.com/docs/guides/database/connecting-to-postgres), không tắt xác minh TLS.

Biến môi trường đã có ưu tiên hơn `.env`. Không dùng tài khoản `postgres` trong ứng dụng.

**Chỉ sau khi bạn chủ động cho phép gửi thông tin đăng nhập tới đúng máy chủ**, kiểm tra quyền đọc bảng bằng lệnh sau (không ghi dữ liệu):

```sh
.venv/bin/python -c 'from src.database import check_connection; print(check_connection())'
```

`True` nghĩa là đã đọc được bảng kể cả khi bảng trống. Khi lỗi, hàm báo lỗi thay vì coi database là rỗng. Kiểm thử trong RAM không xác minh được RPC của nhà cung cấp, TLS, RLS hay quyền trên project thật.

### 4. Vòng đời của một tin

- `upsert_job(job)` nhận `Job` đã chuẩn hóa, trả dòng vừa ghi. Khi trùng ID chỉ cập nhật thông tin tuyển dụng, giữ giá trị cũ nếu tin mới thiếu trường tùy chọn. `first_seen_at` không đổi, `updated_at` thay đổi khi ứng dụng ghi. `job_exists` kiểm tra ID, `get_job` trả dòng hoặc `None`.
- `processing_status`: `found` khi mới tìm thấy, `scored` khi `save_ai_result` lưu đủ điểm 0–10, lý do, kỹ năng phù hợp/thiếu và `scored_at`. Danh sách rỗng khác với chưa chấm. Không nhập nội dung CV vào lý do.
- `notification_status`: `not_sent` → `sent` khi `mark_notified` ghi `notified_at` lần đầu **sau khi Telegram xác nhận thành công**. Hàm chỉ ghi nhận, không tự gửi tin, chấm điểm hay xét điều kiện gửi.
- `user_status`: ban đầu `NULL`, sau đó `saved`, `skipped` hoặc `applied`. `save_job`, `skip_job`, `mark_applied` đổi lựa chọn; `applied` là trạng thái cuối, giữ nguyên `applied_at`. `list_saved_jobs` và `list_applied_jobs` đọc hai danh sách riêng. Đánh dấu đã ứng tuyển không gửi đơn.
- Các hàm thay đổi trạng thái trả `False` nếu không có dòng thỏa điều kiện. Mỗi lệnh ghi dùng một giao dịch. Nếu mất kết nối đúng lúc commit, kiểm tra lại bằng `get_job` trước khi thử lại; không suy ra việc gửi Telegram thành công hay thất bại chỉ từ lỗi database.

## Điều chỉnh bộ lọc

Sửa `config.yaml`, lưu rồi chạy lại `python main.py`. File dùng cú pháp JSON, một phần của YAML 1.2 mà thư viện chuẩn Python đọc được. Giữ dấu ngoặc, dấu nháy kép và dấu phẩy giữa các mục; không thêm chú thích `#`, danh sách dạng gạch đầu dòng hoặc dấu phẩy cuối.

- `max_age_days`: số nguyên không âm. Mặc định `30` để tránh tin cũ mà vẫn bao quát khoảng 10 chu kỳ tìm việc 3 ngày. Tin đúng 30 ngày vẫn qua kiểm tra tuổi. Đổi thành `14` để thu hẹp khoảng thời gian; `0` chỉ nhận tin đăng đúng ngày đối chiếu.
- `locations`: cách viết của Hà Nội. Trong tin có nhiều địa điểm, chỉ cần một địa điểm phù hợp. `Remote` hoặc `Vietnam` một mình không đủ.
- `roles` và `excluded_roles`: từ khóa theo cụm từ trong tiêu đề. Loại trừ ưu tiên hơn cho phép. Ví dụ `Data Engineer (AI)` vẫn bị loại. Không thêm từ chung như `Engineer` vào `roles`.
- `allowed_levels` và `excluded_levels`: cụm từ về cấp độ. Có thể thêm `"Graduate Trainee"` vào `allowed_levels` nếu đã xác nhận tương đương. Điều kiện kinh nghiệm rõ ràng trong JD được ưu tiên hơn nhãn Intern/Fresher. Quy tắc chỉ nhận diện các mẫu câu đã biết, không hiểu mọi cách viết tự nhiên.
- `score_threshold`: số từ 0 đến 10, mặc định `6.5`, dành cho giai đoạn AI Matching. Thay đổi giá trị này **không** thay đổi kết quả lọc hiện tại.

`src/filters.py` trả một `Decision` cho mỗi bản ghi. Xét lần lượt: trùng mã → sai địa điểm → sai vị trí → sai kinh nghiệm → thiếu thông tin → quá cũ → đạt. Mỗi tin chỉ tính một lần theo lý do đầu tiên. Nếu thiếu địa điểm, chưa rõ cấp độ, thiếu ngày đăng hoặc ngày đăng ở tương lai, tin chưa được coi là đạt. Không tự điền ngày. `Passed filters` chỉ có nghĩa là qua bộ lọc, không phải đã được chấm điểm.

## Dữ liệu mẫu và kiểm thử

`main.py` gọi `load_jobs()` trong `src/models.py` để đọc `tests/fixtures/mock_jobs.json`. Mỗi tin cần `source`, `source_job_id` (chuỗi hoặc số nguyên không âm) và `title`. Các trường còn lại có thể thiếu, là `null` hoặc chuỗi trống; cả ba trường hợp đều thành `None`. Nếu có ngày đăng, dùng `YYYY-MM-DD`.

`job_id` được tính từ nguồn và mã gốc, không ghi vào JSON. Tin 01 và 15 trùng mã, chỉ đánh giá lần xuất hiện đầu tiên trong mỗi lượt chạy. Tin 17 mô phỏng cùng vị trí đăng trên nguồn khác nên có mã riêng và không bị gộp. `tests/fixtures/mock_profile.json` là hồ sơ giả để tham khảo, chưa dùng để so khớp.

Khi tạo môi trường mới có `pip`, cài phụ thuộc bằng `python -m pip install -r requirements.txt`. Từ thư mục gốc, sau khi kích hoạt môi trường, chạy kiểm thử. `tests/test_database.py` chặn kết nối PostgreSQL và dùng dữ liệu giả trên SQLite trong RAM; không cần `.env` thật.

```sh
python -m pytest -q
python -m pytest -q tests/test_database.py
python -m pytest -q tests/test_filters.py::test_mock_report_and_duplicates
```

## Chọn Python trong VS Code

1. Mở thư mục gốc dự án trong VS Code. Nhấn `⌘⇧P`, chọn **Python: Select Interpreter**. Nếu không có lệnh này, kiểm tra tiện ích **Python** của Microsoft.
2. Chọn Python 3.12 của `.venv`. Nếu chưa thấy, chọn **Enter interpreter path…** và trỏ tới `.venv/bin/python` trong dự án.
3. Mở terminal mới, chạy `python -c 'import sys; print(sys.executable)'`. Đường dẫn phải nằm trong `.venv/bin/`. Nếu chưa đúng, kích hoạt thủ công như trên.

## Điểm khởi chạy và dữ liệu local

- Khi chạy `python main.py`, Python gọi `main()` qua điều kiện `if __name__ == "__main__"`. Khi dùng `import main`, chương trình không tự in gì.
- `.venv/` tách thư viện của dự án khỏi Python mặc định. `requirements.txt` khai báo Psycopg, python-dotenv và pytest.
- `.env.example` chỉ là mẫu không chứa bí mật. Chỉ module database đọc `.env` khi mở kết nối. `.gitignore` chỉ hướng dẫn Git bỏ qua file chưa được theo dõi, không mã hóa hay xóa lịch sử.
- Nếu sau này cần lưu CV, hồ sơ hoặc dữ liệu cá nhân thật trong dự án, đặt chúng trong `private/`. Chỉ đặt dữ liệu kiểm thử **giả** trong `tests/fixtures/` để Git có thể theo dõi. Kiểm tra đường dẫn bằng `git check-ignore -v -- <đường-dẫn>` trước khi thêm file.
- `git init` tạo kho Git local trong `.git/`, không tạo kho GitHub. Dùng `git status --short` để xem thay đổi. Python có thể tạo `__pycache__/` khi import; pytest có thể tạo `.pytest_cache/` khi chạy kiểm thử.
