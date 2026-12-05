# -*- coding: utf-8 -*-
"""
LAB 7 - Bản đồ tương tác: địa giới hành chính mới + thời tiết (Streamlit)

- Ranh giới xã/phường mới (sau 01/07/2025, không còn quận/huyện):
  GitHub thanglequoc/vietnamese-provinces-database (dựng từ sapnhap.bando.com.vn).
- Thời tiết từ 01/01/2026 đến hôm qua: Open-Meteo (không cần API key).

Chạy:  streamlit run app.py
"""
import json
import math
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from plotly.subplots import make_subplots
from shapely.geometry import mapping, shape

# --------------------------------------------------------------------------
# CẤU HÌNH
# --------------------------------------------------------------------------
RAW = "https://raw.githubusercontent.com/thanglequoc/vietnamese-provinces-database/master/json"
UNITS_URL = f"{RAW}/full_json_generated_data_vn_units.json"
GEOJSON_ROOT = f"{RAW}/geojson"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

DAILY_VARS = ["temperature_2m_mean", "temperature_2m_max", "temperature_2m_min",
              "precipitation_sum", "wind_speed_10m_max"]
TIMEZONE = "Asia/Bangkok"
START_DATE = date(2026, 1, 1)
BATCH_SIZE = 10
GRID = 10  # gộp các xã/phường vào ô lưới 0,1° (~11 km) để giảm số lần gọi API

DEFAULT_PROVINCE = "Hải Phòng"
DEFAULT_COMMUNE = "Nguyễn Lương Bằng"

METRICS = {
    "Nhiệt độ trung bình (°C)": dict(col="temperature_2m_mean", agg="mean", unit="°C", scale="RdYlBu_r"),
    "Nhiệt độ cao nhất (°C)": dict(col="temperature_2m_max", agg="max", unit="°C", scale="OrRd"),
    "Nhiệt độ thấp nhất (°C)": dict(col="temperature_2m_min", agg="min", unit="°C", scale="PuBu_r"),
    "Tổng lượng mưa (mm)": dict(col="precipitation_sum", agg="sum", unit="mm", scale="Blues"),
    "Số ngày mưa (≥ 1 mm)": dict(col="precipitation_sum", agg="rainy", unit="ngày", scale="PuBu"),
    "Gió mạnh nhất (km/h)": dict(col="wind_speed_10m_max", agg="max", unit="km/h", scale="YlGnBu"),
}

st.set_page_config(page_title="Bản đồ thời tiết theo địa giới hành chính mới",
                   page_icon="🗺️", layout="wide")


# --------------------------------------------------------------------------
# TIỆN ÍCH
# --------------------------------------------------------------------------
def no_accent(text):
    text = str(text).replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    return "".join(c for c in text if unicodedata.category(c) != "Mn").lower().strip()


def outline_lonlat(geom):
    """Đường viền polygon -> (lon, lat) có None ngăn cách các vòng."""
    polys = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
    lons, lats = [], []
    for poly in polys:
        xs, ys = poly.exterior.xy
        lons += list(xs) + [None]
        lats += list(ys) + [None]
    return lons, lats


def main_extent(wards):
    """Khung bản đồ phần đất liền: bỏ đảo xa (vd. Bạch Long Vĩ) để không bị thu nhỏ."""
    near = wards[((wards["lon"] - wards["lon"].median()).abs() < 1.0)
                 & ((wards["lat"] - wards["lat"].median()).abs() < 1.0)]
    near = near if len(near) else wards
    return near["minx"].min(), near["miny"].min(), near["maxx"].max(), near["maxy"].max()


def center_zoom(wards):
    minx, miny, maxx, maxy = main_extent(wards)
    span = max(maxx - minx, maxy - miny) or 0.1
    return {"lat": (miny + maxy) / 2, "lon": (minx + maxx) / 2}, round(math.log2(421 / span) - 0.2, 1)


# --------------------------------------------------------------------------
# DỮ LIỆU ĐỊA GIỚI HÀNH CHÍNH (có cache)
# --------------------------------------------------------------------------
def _fetch(url, retries=3):
    for attempt in range(retries):
        try:
            r = requests.get(url, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
        time.sleep(2 * (attempt + 1))
    return None


@st.cache_data(ttl=24 * 3600, show_spinner="Đang tải danh mục đơn vị hành chính ...")
def load_units():
    data = _fetch(UNITS_URL)
    if data is None:
        raise RuntimeError("Không tải được danh mục đơn vị hành chính từ GitHub.")
    # chỉ giữ trường cần dùng
    return [{"Code": p["Code"], "Name": p["Name"], "FullName": p["FullName"], "CodeName": p["CodeName"],
             "Wards": [{"Code": w["Code"], "Name": w["Name"], "FullName": w["FullName"],
                        "CodeName": w["CodeName"]} for w in p["Wards"]]} for p in data]


@st.cache_data(ttl=24 * 3600, show_spinner="Đang tải ranh giới xã/phường ...")
def load_boundaries(province_code, province_codename, ward_list):
    folder = f"{province_code}_{province_codename}"
    prov = _fetch(f"{GEOJSON_ROOT}/{folder}/{folder}.geojson")
    if prov is None:
        raise RuntimeError("Không tải được ranh giới tỉnh/thành.")
    prov_geom = shape(prov["features"][0]["geometry"]).simplify(0.001, preserve_topology=True)

    urls = [f"{GEOJSON_ROOT}/{folder}/wards/{c}_{n}.geojson" for c, n in ward_list]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_fetch, urls))

    rows = []
    for res in results:
        if res is None:
            continue
        feat = res["features"][0]
        props = feat["properties"]
        geom = shape(feat["geometry"])
        pt = geom.representative_point()
        minx, miny, maxx, maxy = geom.bounds
        rows.append({
            "code": str(props["code"]), "name": props["name"], "fullName": props["fullName"],
            "areaKm2": props.get("areaKm2"), "lat": pt.y, "lon": pt.x,
            "cell_lat": round(pt.y * GRID) / GRID, "cell_lon": round(pt.x * GRID) / GRID,
            "minx": minx, "miny": miny, "maxx": maxx, "maxy": maxy,
            "geometry": geom.simplify(0.0004, preserve_topology=True),
        })
    if not rows:
        raise RuntimeError("Không tải được ranh giới xã/phường nào.")
    return pd.DataFrame(rows), prov_geom


# --------------------------------------------------------------------------
# DỮ LIỆU THỜI TIẾT (Open-Meteo, có cache)
# --------------------------------------------------------------------------
def _get(url, params):
    for attempt in range(6):
        r = requests.get(url, params=params, timeout=90)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(10 * (attempt + 1))
            continue
        raise RuntimeError(f"Open-Meteo lỗi {r.status_code}: {r.text[:200]}")
    raise RuntimeError("Open-Meteo đang bận, hãy tải lại trang sau ít phút.")


def _to_frame(js, cells):
    if isinstance(js, dict):
        js = [js]
    frames = []
    for (lat, lon), item in zip(cells, js):
        df = pd.DataFrame(item["daily"])
        df["time"] = pd.to_datetime(df["time"])
        df.insert(0, "cell_lon", lon)
        df.insert(0, "cell_lat", lat)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


@st.cache_data(ttl=6 * 3600, show_spinner="Đang lấy dữ liệu thời tiết từ Open-Meteo (lần đầu có thể mất 1-2 phút) ...")
def load_weather(cells, start_iso, end_iso):
    start = date.fromisoformat(start_iso)
    today = date.today()
    end = min(date.fromisoformat(end_iso), today - timedelta(days=1))
    archive_end = min(end, today - timedelta(days=7))  # kho lưu trữ trễ vài ngày
    parts = []
    for i in range(0, len(cells), BATCH_SIZE):
        chunk = cells[i:i + BATCH_SIZE]
        common = {"latitude": ",".join(str(c[0]) for c in chunk),
                  "longitude": ",".join(str(c[1]) for c in chunk),
                  "daily": ",".join(DAILY_VARS), "timezone": TIMEZONE}
        frames = []
        if start <= archive_end:
            js = _get(ARCHIVE_URL, {**common, "start_date": start.isoformat(),
                                    "end_date": archive_end.isoformat()})
            frames.append(_to_frame(js, chunk))
        if end > archive_end:  # vài ngày gần nhất lấy từ API dự báo (past_days)
            past = min((today - archive_end).days + 1, 92)
            js = _get(FORECAST_URL, {**common, "past_days": past, "forecast_days": 1})
            f = _to_frame(js, chunk)
            frames.append(f[(f["time"].dt.date > archive_end) & (f["time"].dt.date <= end)])
        parts.append(pd.concat(frames, ignore_index=True))
        time.sleep(0.5)
    df = pd.concat(parts, ignore_index=True)
    return df.drop_duplicates(["cell_lat", "cell_lon", "time"]).reset_index(drop=True)


# --------------------------------------------------------------------------
# TỔNG HỢP
# --------------------------------------------------------------------------
def aggregate(df, metric, by):
    g = df.groupby(by)[metric["col"]]
    if metric["agg"] == "rainy":
        s = g.agg(lambda x: int((x >= 1).sum()))
    elif metric["agg"] == "sum":
        s = g.sum(min_count=1)
    else:
        s = getattr(g, metric["agg"])()
    return s.rename("value").reset_index()


def summary_table(daily, wards):
    out = wards[["code", "fullName", "areaKm2"]].copy()
    for name, key in [("Nhiệt độ TB (°C)", "Nhiệt độ trung bình (°C)"),
                      ("Nhiệt độ cao nhất (°C)", "Nhiệt độ cao nhất (°C)"),
                      ("Nhiệt độ thấp nhất (°C)", "Nhiệt độ thấp nhất (°C)"),
                      ("Tổng mưa (mm)", "Tổng lượng mưa (mm)"),
                      ("Số ngày mưa", "Số ngày mưa (≥ 1 mm)"),
                      ("Gió mạnh nhất (km/h)", "Gió mạnh nhất (km/h)")]:
        a = aggregate(daily, METRICS[key], ["code"]).rename(columns={"value": name})
        out = out.merge(a, on="code", how="left")
    return out.round(2)


# --------------------------------------------------------------------------
# BẢN ĐỒ
# --------------------------------------------------------------------------
def _cls():
    if hasattr(go, "Choroplethmap"):
        return go.Choroplethmap, go.Scattermap, "map"
    return go.Choroplethmapbox, go.Scattermapbox, "mapbox"


def geojson_of(wards):
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": r.code, "properties": {"code": r.code},
         "geometry": json.loads(json.dumps(mapping(r.geometry)))} for r in wards.itertuples()]}


def make_map(wards, prov_geom, values, monthly, metric, label, home_code, opacity):
    Choro, Scatter, key = _cls()
    codes = wards["code"].tolist()
    names = wards.set_index("code")["fullName"]
    center, zoom = center_zoom(wards)
    unit = metric["unit"]

    if monthly is None:
        z = values.set_index("code")["value"].reindex(codes)
        zmin, zmax, months = float(z.min()), float(z.max()), []
    else:
        pivot = monthly.pivot(index="code", columns="month", values="value").reindex(codes)
        months = list(pivot.columns)
        z = pivot[months[0]]
        zmin, zmax = float(pivot.min().min()), float(pivot.max().max())

    fig = go.Figure(Choro(
        geojson=geojson_of(wards), locations=codes, featureidkey="id", z=z,
        text=[names[c] for c in codes], colorscale=metric["scale"], zmin=zmin, zmax=zmax,
        marker_opacity=opacity, marker_line_width=0.4, marker_line_color="white",
        colorbar_title=unit,
        hovertemplate="<b>%{text}</b><br>" + label + ": %{z:.1f} " + unit + "<extra></extra>"))

    lons, lats = outline_lonlat(prov_geom)
    fig.add_trace(Scatter(lon=lons, lat=lats, mode="lines", line=dict(color="#333", width=1.5),
                          name="Ranh giới tỉnh/thành", hoverinfo="skip", showlegend=False))
    if home_code in names.index:
        hg = wards.set_index("code").loc[home_code, "geometry"]
        lons, lats = outline_lonlat(hg)
        fig.add_trace(Scatter(lon=lons, lat=lats, mode="lines", line=dict(color="red", width=3),
                              name=f"Quê tôi: {names[home_code]}", hoverinfo="name"))

    layout = dict(height=680, margin=dict(l=0, r=0, t=10, b=0),
                  legend=dict(x=0.01, y=0.99, bgcolor="rgba(255,255,255,0.8)"),
                  **{f"{key}_style": "carto-positron", f"{key}_center": center, f"{key}_zoom": zoom})
    if months:
        fig.frames = [go.Frame(data=[Choro(z=pivot[m])], traces=[0], name=m) for m in months]
        steps = [dict(method="animate", label=m,
                      args=[[m], {"frame": {"duration": 0, "redraw": True}, "mode": "immediate"}])
                 for m in months]
        layout["sliders"] = [dict(active=0, steps=steps, currentvalue={"prefix": "Tháng: "}, pad={"t": 10})]
        layout["updatemenus"] = [dict(type="buttons", showactive=False, x=0.02, y=0.02, xanchor="left",
                                      buttons=[dict(label="▶ Chạy", method="animate",
                                                    args=[None, {"frame": {"duration": 900, "redraw": True},
                                                                 "fromcurrent": True}])])]
    fig.update_layout(**layout)
    return fig


def make_daily_chart(daily, home_code, home_name):
    prov = daily.groupby("time").agg(tb=("temperature_2m_mean", "mean"), mua=("precipitation_sum", "mean")).reset_index()
    h = daily[daily["code"] == home_code].sort_values("time")
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.09,
                        specs=[[{}], [{"secondary_y": True}]],
                        subplot_titles=("Nhiệt độ (°C)", "Lượng mưa (mm/ngày) và mưa tích lũy (mm)"))
    fig.add_trace(go.Scatter(x=h["time"], y=h["temperature_2m_max"], name="Cao nhất", line=dict(color="#d62728", width=1)), 1, 1)
    fig.add_trace(go.Scatter(x=h["time"], y=h["temperature_2m_min"], name="Thấp nhất", line=dict(color="#1f77b4", width=1),
                             fill="tonexty", fillcolor="rgba(150,150,150,0.2)"), 1, 1)
    fig.add_trace(go.Scatter(x=h["time"], y=h["temperature_2m_mean"], name=f"TB {home_name}", line=dict(color="red", width=2)), 1, 1)
    fig.add_trace(go.Scatter(x=prov["time"], y=prov["tb"], name="TB toàn tỉnh/thành", line=dict(color="gray", width=1.5, dash="dot")), 1, 1)
    fig.add_trace(go.Bar(x=h["time"], y=h["precipitation_sum"], name=f"Mưa {home_name}", marker_color="#4c78a8"), 2, 1)
    fig.add_trace(go.Scatter(x=h["time"], y=h["precipitation_sum"].fillna(0).cumsum(), name="Mưa tích lũy",
                             line=dict(color="#1f3b73", width=2)), 2, 1, secondary_y=True)
    fig.update_layout(height=650, hovermode="x unified", margin=dict(l=0, r=0, t=40, b=0))
    return fig


# --------------------------------------------------------------------------
# GIAO DIỆN
# --------------------------------------------------------------------------
def main():
    st.title("🗺️ Bản đồ thời tiết theo địa giới hành chính mới")
    st.caption("Ranh giới xã/phường sau 01/07/2025 (hai cấp: tỉnh/thành → xã/phường, không còn quận/huyện) "
               "kết hợp dữ liệu thời tiết từ 01/01/2026 đến hôm qua.")

    try:
        units = load_units()
    except Exception as e:  # noqa: BLE001
        st.error(f"Lỗi tải dữ liệu: {e}")
        st.stop()

    # ---- Thanh bên: bộ lọc ----
    with st.sidebar:
        st.header("Bộ lọc")
        names = sorted(p["Name"] for p in units)
        province_name = st.selectbox("Tỉnh/thành phố", names,
                                     index=names.index(DEFAULT_PROVINCE) if DEFAULT_PROVINCE in names else 0)
    province = next(p for p in units if p["Name"] == province_name)

    try:
        wards, prov_geom = load_boundaries(province["Code"], province["CodeName"],
                                           tuple((w["Code"], w["CodeName"]) for w in province["Wards"]))
    except Exception as e:  # noqa: BLE001
        st.error(f"Lỗi tải ranh giới: {e}")
        st.stop()

    wards = wards.sort_values("fullName").reset_index(drop=True)
    yesterday = date.today() - timedelta(days=1)

    with st.sidebar:
        options = wards["fullName"].tolist()
        default_idx = next((i for i, n in enumerate(wards["name"])
                            if no_accent(n) == no_accent(DEFAULT_COMMUNE)), 0)
        home_full = st.selectbox("Xã/phường quê tôi (tô viền đỏ)", options, index=default_idx,
                                 key=f"commune_{province['Code']}")
        rng = st.date_input("Khoảng ngày", value=(START_DATE, yesterday),
                            min_value=START_DATE, max_value=yesterday, format="DD/MM/YYYY")
        metric_label = st.selectbox("Chỉ số hiển thị trên bản đồ", list(METRICS))
        mode = st.radio("Kiểu bản đồ", ["Tổng hợp cả giai đoạn", "Theo từng tháng (thanh trượt)"])
        opacity = st.slider("Độ đậm màu", 0.2, 1.0, 0.8, 0.05)
        st.caption("Dữ liệu: ranh giới từ GitHub *vietnamese-provinces-database*; "
                   "thời tiết từ [Open-Meteo](https://open-meteo.com) (CC BY 4.0).")

    if not (isinstance(rng, (tuple, list)) and len(rng) == 2):
        st.info("Hãy chọn đủ ngày bắt đầu và ngày kết thúc.")
        st.stop()
    start, end = rng
    home_code = wards.loc[wards["fullName"] == home_full, "code"].iloc[0]

    # ---- Thời tiết ----
    cells = tuple(sorted({(r.cell_lat, r.cell_lon) for r in wards.itertuples()}))
    try:
        cell_weather = load_weather(cells, START_DATE.isoformat(), yesterday.isoformat())
    except Exception as e:  # noqa: BLE001
        st.error(f"Không lấy được dữ liệu thời tiết: {e}")
        st.stop()

    daily = wards[["code", "cell_lat", "cell_lon"]].merge(cell_weather, on=["cell_lat", "cell_lon"])
    daily = daily[(daily["time"].dt.date >= start) & (daily["time"].dt.date <= end)]
    if daily.empty:
        st.warning("Không có dữ liệu trong khoảng ngày đã chọn.")
        st.stop()

    metric = METRICS[metric_label]
    summary = summary_table(daily, wards)
    me = summary[summary["code"] == home_code].iloc[0]

    # ---- Chỉ số của xã/phường quê tôi ----
    st.subheader(f"📍 {home_full}, {province['FullName']}")
    rank = int((summary["Tổng mưa (mm)"] > me["Tổng mưa (mm)"]).sum()) + 1
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Nhiệt độ trung bình", f"{me['Nhiệt độ TB (°C)']:.1f} °C")
    c2.metric("Tổng lượng mưa", f"{me['Tổng mưa (mm)']:.0f} mm")
    c3.metric("Số ngày mưa (≥ 1 mm)", f"{int(me['Số ngày mưa'])} ngày")
    c4.metric("Hạng mưa nhiều", f"{rank}/{len(summary)}")

    tab_map, tab_day, tab_rank, tab_info = st.tabs(["🗺️ Bản đồ", "📈 Theo ngày", "📊 Bảng xếp hạng", "ℹ️ Giới thiệu"])

    with tab_map:
        if mode.startswith("Tổng hợp"):
            fig = make_map(wards, prov_geom, aggregate(daily, metric, ["code"]), None, metric,
                           metric_label.split(" (")[0], home_code, opacity)
        else:
            d = daily.copy()
            d["month"] = d["time"].dt.to_period("M").astype(str)
            fig = make_map(wards, prov_geom, None, aggregate(d, metric, ["code", "month"]), metric,
                           metric_label.split(" (")[0], home_code, opacity)
        st.plotly_chart(fig, config={"scrollZoom": True})
        st.caption("Rê chuột để xem số liệu từng xã/phường, cuộn chuột để phóng to/thu nhỏ, kéo để di chuyển.")

    with tab_day:
        st.plotly_chart(make_daily_chart(daily, home_code, home_full))

    with tab_rank:
        order = st.selectbox("Sắp xếp theo", [c for c in summary.columns if c not in ("code", "fullName", "areaKm2")],
                             index=3)
        table = summary.sort_values(order, ascending=False).reset_index(drop=True)
        table.insert(0, "Hạng", table.index + 1)
        table = table.rename(columns={"fullName": "Xã/phường", "areaKm2": "Diện tích (km²)"}).drop(columns="code")
        st.dataframe(table, hide_index=True)
        st.download_button("⬇️ Tải bảng số liệu (CSV)", table.to_csv(index=False).encode("utf-8-sig"),
                           file_name="thoi_tiet_xa_phuong.csv", mime="text/csv")

    with tab_info:
        st.markdown(f"""
**Đơn vị hành chính:** {province['FullName']} hiện có **{len(wards)} xã/phường/đặc khu** (mô hình hai cấp, hiệu lực từ 01/07/2025).

**Nguồn dữ liệu**
- Ranh giới: GitHub `thanglequoc/vietnamese-provinces-database` (GeoJSON, dựng từ trang `sapnhap.bando.com.vn` của Nhà xuất bản Tài nguyên Môi trường và Bản đồ Việt Nam).
- Thời tiết: [Open-Meteo](https://open-meteo.com) (dữ liệu tái phân tích theo lưới và dự báo), múi giờ Asia/Bangkok.

**Lưu ý**
- Thời tiết lấy theo ô lưới 0,1° (khoảng 11 km) tại điểm nằm trong từng xã/phường, nên các xã gần nhau có thể cùng số liệu. Đây không phải số đo trực tiếp của trạm khí tượng.
- Dữ liệu đến hết ngày hôm qua ({yesterday:%d/%m/%Y}); vài ngày gần nhất lấy từ API dự báo nên có thể được hiệu chỉnh lại sau.
- Ranh giới hành chính có thể thay đổi theo các nghị quyết mới, và đã được làm đơn giản hóa nhẹ để bản đồ tải nhanh.
""")


main()
