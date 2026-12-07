# Changelog

## [2.8.0] - 2026-12-08

### Added
- Nút **Tóm tắt ngay** và service `vn_news_summary.summarize_now`: gọi AI ngay (bỏ qua giờ im lặng và bản tin đã chốt) để kiểm tra kết nối, báo model đã dùng, thời gian và lỗi.

## [2.7.0] - 2026-12-06

### Added
- Báo lỗi khi không tạo được bản tin (AI, RSS, cấu hình): thông báo trên Home Assistant, đẩy lên điện thoại qua `notify_service` (tối đa 1 lần/ngày), và sensor trạng thái.
- Lọc tin đã hiển thị ở các ngày trước (theo link và tiêu đề, nhớ 30 ngày); chỉ lấy tin đăng trong 48 giờ.
- Lưu bản tin và lịch sử tin qua các lần khởi động lại.
- Unit test cho phần tạo bản tin (`tests/`).
- AI tóm tắt từ nội dung bài báo (không chỉ tiêu đề); không đọc được bài thì dùng mô tả RSS và ghi cảnh báo.

### Changed
- Mỗi ngày chốt một bản tin; không đủ tin mới thì ít tin hơn.
- Cập nhật ngay khi hết giờ im lặng; không còn hiển thị bản tin của hôm trước.
- AI trả thiếu tóm tắt được coi là lỗi (thử lại / dùng fallback model) thay vì hiện "Không có tóm tắt".

### Fixed
- Đọc được ngày đăng dạng múi giờ `+07` (genk).
- Podcast không còn bỏ mất tin cuối: độ dài mỗi tin được chia theo giới hạn giọng đọc, tin không vừa không bị tính là đã xem.
- Gộp cách đặt entity ID của repo và bản đang chạy: không đổi entity đã đăng ký.

## [2.6.3] - 2026-10-11

### Added
- Standardized brand images (`icon.png`, `icon@2x.png`, `logo.png`, `logo@2x.png`) in `brand/` folder following Home Assistant 2026.3+ Brands specification.
- Converted brand images to compliant 8-bit RGBA PNG format.
