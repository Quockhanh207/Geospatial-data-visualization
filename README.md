# Bản đồ thời tiết theo địa giới hành chính mới (Streamlit)

Ứng dụng bản đồ tương tác: ranh giới xã/phường mới (sau 01/07/2025, không còn quận/huyện)
của một tỉnh/thành, tô màu theo dữ liệu thời tiết từ 01/01/2026 đến hôm qua.
Mặc định: Hải Phòng, xã Nguyễn Lương Bằng được tô viền đỏ.

## Chạy trên máy

    python -m pip install -r requirements.txt
    streamlit run app.py

## Đưa lên Streamlit Community Cloud

1. Tạo repo GitHub, đưa `app.py` và `requirements.txt` vào (cùng thư mục gốc).
2. Vào https://share.streamlit.io, đăng nhập bằng GitHub, chọn **Create app**.
3. Chọn repo, nhánh, file chính `app.py`, rồi **Deploy**.

Lần mở đầu tiên ứng dụng tải ranh giới và thời tiết nên mất khoảng 1–2 phút;
sau đó dữ liệu được lưu tạm (ranh giới 24 giờ, thời tiết 6 giờ).

## Đổi tỉnh/xã mặc định

Sửa hai dòng đầu phần cấu hình trong `app.py`:

    DEFAULT_PROVINCE = "Hải Phòng"
    DEFAULT_COMMUNE = "Nguyễn Lương Bằng"

## Nguồn dữ liệu

- Ranh giới: GitHub `thanglequoc/vietnamese-provinces-database` (dựng từ sapnhap.bando.com.vn).
- Thời tiết: Open-Meteo (https://open-meteo.com), giấy phép CC BY 4.0, dùng miễn phí cho mục đích phi thương mại.
