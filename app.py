from pathlib import Path
from zipfile import BadZipFile

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from quality import (
    calculate_capability,
    calculate_metrics,
    get_column_options,
    load_measurements,
    prepare_series,
)


st.set_page_config(page_title="외경 공정 품질 모니터링", page_icon="📏", layout="wide")
st.markdown(
    """
    <style>
    .block-container { padding-top: 2rem; }
    [data-testid="stMetric"] {
        background: #f5f7fb; border: 1px solid #e8ebf2;
        padding: 1rem; border-radius: 0.75rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("📏 외경 공정 품질 모니터링")
st.caption("제품별 측정값을 주기적으로 갱신하고, 3σ 관리한계와 공정능력을 확인합니다.")

with st.sidebar:
    st.header("데이터 및 기준")
    refresh_seconds = st.selectbox("자동 새로고침 주기", [5, 10, 30, 60], index=1, format_func=lambda value: f"{value}초")
    uploaded_file = st.file_uploader("Excel 또는 CSV 데이터 업로드", type=["xlsx", "xlsm", "csv"])
    st.caption("업로드하지 않으면 앱 폴더의 data.xlsx를 사용합니다.")

    lsl = st.number_input(
        "LSL · 규격 하한", value=None, step=0.001, format="%.6f", placeholder="규격 하한 입력"
    )
    usl = st.number_input(
        "USL · 규격 상한", value=None, step=0.001, format="%.6f", placeholder="규격 상한 입력"
    )

    st.divider()
    st.caption("관리한계(UCL/LCL)는 공정 데이터 기반입니다. 규격한계(USL/LSL)와는 다른 기준입니다.")

data_path = Path(__file__).with_name("data.xlsx")
source_name = uploaded_file.name if uploaded_file else data_path.name

@st.fragment(run_every=f"{refresh_seconds}s")
def render_dashboard() -> None:
    try:
        if uploaded_file:
            uploaded_file.seek(0)
            frame = load_measurements(uploaded_file, uploaded_file.name)
        else:
            if not data_path.exists():
                st.error("data.xlsx를 찾지 못했습니다. Excel/CSV 파일을 업로드해 주세요.")
                return
            frame = load_measurements(data_path, data_path.name)
    except (ValueError, OSError, BadZipFile, pd.errors.ParserError, ImportError) as error:
        st.error(f"파일 처리 중 오류가 발생했습니다: {error}")
        return

    numeric_columns, default_measurement, default_time, default_product = get_column_options(frame)
    if not numeric_columns:
        st.error("측정값으로 사용할 숫자 열이 없습니다.")
        return

    st.subheader("조회 조건")
    col_product, col_measurement, col_time = st.columns(3)
    with col_product:
        if default_product:
            products = ["전체"] + sorted(frame[default_product].dropna().astype(str).unique().tolist())
            selected_product = st.selectbox("제품", products, key=f"product-{source_name}")
        else:
            selected_product = None
            st.info("제품 구분 열이 없어 전체 데이터를 표시합니다.")
    with col_measurement:
        selected_measurement = st.selectbox(
            "외경 측정 열",
            numeric_columns,
            index=numeric_columns.index(default_measurement) if default_measurement in numeric_columns else 0,
            key=f"measurement-{source_name}",
        )
    with col_time:
        time_options = ["사용 안 함"] + [str(column) for column in frame.columns]
        time_index = time_options.index(default_time) if default_time in time_options else 0
        selected_time = st.selectbox("측정 시각 열 (선택)", time_options, index=time_index, key=f"time-{source_name}")
        if selected_time == "사용 안 함":
            selected_time = None

    try:
        series = prepare_series(
            frame,
            selected_measurement,
            selected_time,
            default_product,
            selected_product,
        )
    except ValueError as error:
        st.warning(str(error))
        return

    metrics = calculate_metrics(series["측정값"])
    if metrics["mean"] is None:
        st.warning("유효한 측정값이 없습니다.")
        return

    st.caption(
        f"데이터: `{source_name}` · 마지막 갱신: {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S')} · "
        f"측정 수: {metrics['count']:,}"
    )
    if metrics["ucl"] is None:
        st.warning("3σ 관리한계 계산에는 변동 추정을 위한 측정값이 최소 2개 필요합니다.")

    kpi1, kpi2, kpi3, kpi4 = st.columns(4)
    latest = float(series["측정값"].iloc[-1])
    kpi1.metric("최근 외경", f"{latest:.6f}")
    kpi2.metric("평균", f"{metrics['mean']:.6f}")
    kpi3.metric("UCL · 3σ 상한", f"{metrics['ucl']:.6f}" if metrics["ucl"] is not None else "계산 불가")
    kpi4.metric("LCL · 3σ 하한", f"{metrics['lcl']:.6f}" if metrics["lcl"] is not None else "계산 불가")

    if metrics["out_of_control"] is not None:
        if metrics["out_of_control"]:
            st.error(f"관리한계 이탈: {metrics['out_of_control']}건 — 공정 원인 확인이 필요합니다.")
        else:
            st.success("현재 표시된 측정값은 3σ 관리한계 안에 있습니다.")

    chart = go.Figure()
    chart.add_trace(
        go.Scatter(
            x=series["차트 기준"],
            y=series["측정값"],
            mode="lines+markers",
            name="외경 측정값",
            line={"color": "#2563eb", "width": 2},
            marker={"size": 6},
        )
    )
    if metrics["ucl"] is not None:
        chart.add_hline(y=metrics["ucl"], line_color="#dc2626", line_dash="dash", annotation_text="UCL")
        chart.add_hline(y=metrics["mean"], line_color="#64748b", line_dash="dot", annotation_text="평균")
        chart.add_hline(y=metrics["lcl"], line_color="#dc2626", line_dash="dash", annotation_text="LCL")

    capability = None
    if lsl is not None and usl is not None:
        if lsl >= usl:
            st.error("규격 하한(LSL)은 규격 상한(USL)보다 작아야 합니다.")
        else:
            capability = calculate_capability(metrics, lsl, usl)
            chart.add_hline(y=usl, line_color="#f59e0b", line_dash="dashdot", annotation_text="USL")
            chart.add_hline(y=lsl, line_color="#f59e0b", line_dash="dashdot", annotation_text="LSL")

    chart.update_layout(
        title="외경 개별값 관리도",
        xaxis_title="측정 시각" if selected_time else "측정 순서",
        yaxis_title="외경",
        height=440,
        margin={"l": 20, "r": 20, "t": 55, "b": 20},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1},
        hovermode="x unified",
    )
    st.plotly_chart(chart, use_container_width=True)

    st.subheader("외경 측정값 히스토그램")
    histogram = go.Figure()
    histogram.add_trace(
        go.Histogram(
            x=series["측정값"],
            nbinsx=min(40, max(5, int(len(series) ** 0.5))),
            name="측정값 분포",
            marker_color="#2563eb",
            opacity=0.82,
            hovertemplate="외경: %{x:.6f}<br>빈도: %{y}<extra></extra>",
        )
    )
    histogram.add_vline(
        x=metrics["mean"],
        line_color="#64748b",
        line_dash="dot",
        annotation_text="평균",
    )
    if capability is not None:
        histogram.add_vline(
            x=lsl,
            line_color="#f59e0b",
            line_dash="dashdot",
            annotation_text="LSL",
        )
        histogram.add_vline(
            x=usl,
            line_color="#f59e0b",
            line_dash="dashdot",
            annotation_text="USL",
        )
    histogram.update_layout(
        xaxis_title="외경",
        yaxis_title="빈도",
        height=360,
        margin={"l": 20, "r": 20, "t": 30, "b": 20},
        bargap=0.08,
        showlegend=False,
    )
    st.plotly_chart(histogram, use_container_width=True)

    st.subheader("공정 능력")
    if capability is None:
        capability_cols = st.columns(4)
        for column, label in zip(capability_cols, ["Cp", "Cpk", "Pp", "Ppk"]):
            column.metric(label, "—")
        if lsl is None or usl is None:
            st.info("사이드바에 제품 규격 하한(LSL)과 상한(USL)을 입력하면 공정능력 지표를 계산합니다.")
    else:
        labels = [
            ("Cp", capability["cp"]),
            ("Cpk", capability["cpk"]),
            ("Pp", capability["pp"]),
            ("Ppk", capability["ppk"]),
        ]
        capability_cols = st.columns(4)
        for column, (label, value) in zip(capability_cols, labels):
            column.metric(label, f"{value:.3f}" if value is not None else "계산 불가")
        if capability["cpk"] is not None:
            if metrics["out_of_control"]:
                st.warning("관리한계 이탈이 있어 공정 안정성이 확인되지 않았습니다. Cp/Cpk는 참고치로만 해석하세요.")
            if capability["cpk"] < 1:
                st.error("Cpk < 1.00: 공정 산포 또는 평균 위치가 규격을 만족하지 못할 수 있습니다.")
            elif capability["cpk"] < 1.33:
                st.warning("Cpk 1.00–1.33: 일반적인 참고 기준으로 개선 여지가 있습니다.")
            else:
                st.success("Cpk ≥ 1.33: 일반적인 참고 기준을 충족합니다. 고객/사내 기준을 우선 적용하세요.")
    st.caption(
        "Cp/Cpk는 이동범위 평균 ÷ 1.128로 추정한 단기(군내) 표준편차를 사용하고, "
        "Pp/Ppk는 전체 표본 표준편차를 사용합니다. 1.33은 참고 기준이며 안정 공정에서 해석해야 합니다."
    )

    st.subheader("최근 측정 데이터")
    display_columns = []
    for column in [selected_time, default_product, selected_measurement]:
        if column and column not in display_columns:
            display_columns.append(column)
    st.dataframe(
        series[display_columns].tail(20).iloc[::-1],
        use_container_width=True,
        hide_index=True,
    )

    csv = series[display_columns].to_csv(index=False).encode("utf-8-sig")
    st.download_button("현재 조회 데이터 CSV 다운로드", csv, "outer_diameter_measurements.csv", "text/csv")

render_dashboard()
