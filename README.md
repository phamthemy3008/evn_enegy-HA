# EVN Power Insights cho Home Assistant

[Tiếng Việt](README.md) | [English](README_en.md)

Tích hợp này lấy dữ liệu điện năng tiêu thụ từ các cổng EVN theo khu vực và hiển thị trên Home Assistant thông qua các sensor. Hỗ trợ cài đặt qua UI, tự động nhận diện tổng công ty EVN dựa trên mã khách hàng.

## Tính năng
- Theo dõi nhiều mã khách hàng trên cùng một HA.
- Tự động xác định chi nhánh EVN.
- Thống kê điện năng theo **ngày tiêu thụ thực tế** cho Energy Dashboard (tự bù các ngày bị thiếu trong 30 ngày gần nhất với EVNHCMC).
- Tự yêu cầu đăng nhập lại khi EVN từ chối mật khẩu đã lưu.
- Hỗ trợ 5 tổng công ty EVN: EVNHANOI, EVNHCMC, EVNNPC, EVNCPC, EVNSPC.

## Yêu cầu
- Home Assistant 2025.11.0 trở lên.
- Công tơ điện tử đo xa có dữ liệu theo ngày.
- Tài khoản EVN hợp lệ (username/password).

## Cài đặt
### Qua HACS (Khuyến nghị)
1. Mở HACS trong Home Assistant.
2. Vào tab "Integrations".
3. Click vào menu 3 chấm ở góc trên bên phải.
4. Chọn "Custom repositories".
5. Thêm repository URL và chọn category "Integration".
6. Tìm "EVN Power Insights" và click "Install".
7. Restart Home Assistant.

### Cài đặt thủ công
1. Copy thư mục `custom_components/evn_power_insights` vào thư mục `custom_components` của Home Assistant.
2. Restart Home Assistant.
3. Vào Settings > Devices & Services > Add Integration.
4. Tìm "EVN Power Insights" và làm theo hướng dẫn.

## Cấu hình
1. Vào Settings > Devices & Services > Add Integration > "EVN Power Insights".
2. Nhập `Mã khách hàng` (11–13 ký tự, thường bắt đầu bằng `P`).
3. Xác nhận thông tin chi nhánh EVN.
4. Nhập `Username`, `Password`, và `Ngày bắt đầu hóa đơn` (chỉ yêu cầu ở một số khu vực; ví dụ EVNCPC không cần).

## Sensor và Energy Dashboard
- Sensor `sensor.<mã_kh>_energy_total` (**Tổng điện năng**): chỉ số công tơ mới nhất, dùng để hiển thị.
- Thống kê `evn_power_insights:<mã_kh>_energy_backdate` (**EVN Power Insights: <mã KH> EVN Energy (theo thoi diem do)**): điện năng gắn đúng vào ngày tiêu thụ. **Đây là nguồn dùng cho Energy Dashboard.**

Thêm vào Energy Dashboard:
1. Settings → Dashboards → Energy → Electricity grid → Add consumption.
2. Chọn thống kê **EVN Power Insights: <mã KH> EVN Energy (theo thoi diem do)**.

> Không chọn sensor `Tổng điện năng`: HA sẽ tính lượng điện vào giờ integration lấy dữ liệu, không phải ngày tiêu thụ, nên cột sẽ bị lệch ngày.

Từ v0.2.0, hai sensor `EVN Energy (theo thoi diem do)` (`energy_total_derived`) và `Điện năng tiêu thụ (giữa 2 lần cập nhật)` (`energy_delta`) đã bị xoá vì cùng gặp lỗi lệch ngày nói trên. Nếu Energy Dashboard của bạn đang dùng một trong hai sensor này, hãy đổi sang thống kê ở trên.

## Giới hạn
- Dữ liệu được kiểm tra mỗi 2 giờ (EVN thường chỉ cập nhật chỉ số 1 lần/ngày), không tức thì.
- EVN chốt chỉ số lúc 00:00, nên lượng điện của hôm nay chỉ xuất hiện vào ngày mai.
- Ghi thống kê theo từng ngày (có bù dữ liệu thiếu) hiện mới áp dụng cho EVNHCMC. Các khu vực khác vẫn dùng cách ghi cũ.

## Hỗ trợ
Vui lòng tạo issue trên GitHub repository.

## Nguồn tham khảo
- https://github.com/trvqhuy/nestup_evn/tree/main
