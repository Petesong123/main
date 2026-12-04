from __future__ import annotations

from io import BytesIO, StringIO
from pathlib import Path
import re
from typing import BinaryIO

import pandas as pd


MEASUREMENT_NAMES = {"외경", "외경값", "측정값", "측정치", "diameter", "outerdiameter", "measurement", "value"}
TIME_NAMES = {"측정시간", "측정일시", "timestamp", "datetime", "date", "time"}
PRODUCT_NAMES = {"제품", "제품명", "품번", "제품코드", "product", "productname", "partnumber"}
ORDER_NAMES = {"순서", "가공순서", "측정순서", "번호", "no", "index", "sequence", "seq"}
MOVING_RANGE_D2 = 1.128


def normalize_name(value: object) -> str:
    return re.sub(r"[\s_\-./()\[\]]+", "", str(value).strip().lower())


def _read_raw(source: str | Path | BinaryIO, filename: str) -> pd.DataFrame:
    suffix = Path(filename).suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        return pd.read_excel(source, header=None)
    if suffix == ".csv":
        if hasattr(source, "seek"):
            source.seek(0)
        return pd.read_csv(source, header=None, encoding="utf-8-sig")
    raise ValueError("지원 형식은 .xlsx, .xlsm, .csv입니다.")


def load_measurements(source: str | Path | BinaryIO, filename: str) -> pd.DataFrame:
    """Load a spreadsheet or CSV, finding a meaningful header below blank rows."""
    raw = _read_raw(source, filename).dropna(how="all").reset_index(drop=True)
    if raw.empty:
        raise ValueError("파일에 읽을 데이터가 없습니다.")

    header_row: int | None = None
    for row_index, row in raw.iterrows():
        names = {normalize_name(value) for value in row if pd.notna(value)}
        if names & MEASUREMENT_NAMES:
            header_row = row_index
            break

    if header_row is None:
        first_row = raw.iloc[0]
        if any(isinstance(value, str) and value.strip() for value in first_row if pd.notna(value)):
            header_row = 0

    if header_row is None:
        frame = raw.copy()
        frame.columns = [f"열 {index + 1}" for index in range(len(frame.columns))]
    else:
        headers = []
        for index, value in enumerate(raw.iloc[header_row].tolist()):
            headers.append(str(value).strip() if pd.notna(value) and str(value).strip() else f"열 {index + 1}")
        frame = raw.iloc[header_row + 1 :].copy()
        frame.columns = headers

    frame = frame.dropna(how="all").reset_index(drop=True)
    if frame.empty:
        raise ValueError("헤더 아래에 데이터가 없습니다.")
    return frame


def get_column_options(frame: pd.DataFrame) -> tuple[list[str], str | None, str | None, str | None]:
    numeric_columns = []
    for column in frame.columns:
        values = pd.to_numeric(frame[column], errors="coerce")
        if values.notna().sum() > 0:
            numeric_columns.append(str(column))

    measurement = next(
        (str(column) for column in frame.columns if normalize_name(column) in MEASUREMENT_NAMES),
        None,
    )
    time_column = next(
        (str(column) for column in frame.columns if normalize_name(column) in TIME_NAMES),
        None,
    )
    product_column = next(
        (str(column) for column in frame.columns if normalize_name(column) in PRODUCT_NAMES),
        None,
    )

    if measurement is None:
        non_order_columns = [
            column for column in numeric_columns if normalize_name(column) not in ORDER_NAMES
        ]
        measurement = (non_order_columns or numeric_columns or [None])[0]
    return numeric_columns, measurement, time_column, product_column


def prepare_series(
    frame: pd.DataFrame,
    measurement_column: str,
    time_column: str | None = None,
    product_column: str | None = None,
    product: str | None = None,
) -> pd.DataFrame:
    selected = frame.copy()
    if product_column and product and product != "전체":
        selected = selected[selected[product_column].astype(str) == product]

    selected["측정값"] = pd.to_numeric(selected[measurement_column], errors="coerce")
    selected = selected.dropna(subset=["측정값"]).copy()
    if time_column:
        selected["측정시각"] = pd.to_datetime(selected[time_column], errors="coerce")
        if selected["측정시각"].notna().any():
            selected = selected.sort_values("측정시각", kind="stable")
            selected["차트 기준"] = selected["측정시각"]
        else:
            selected["차트 기준"] = range(1, len(selected) + 1)
    else:
        selected["차트 기준"] = range(1, len(selected) + 1)
    selected = selected.reset_index(drop=True)
    if selected.empty:
        raise ValueError("선택한 제품과 측정 열에서 유효한 숫자 데이터를 찾지 못했습니다.")
    return selected


def calculate_metrics(values: pd.Series | list[float]) -> dict[str, float | int | None]:
    measurements = pd.to_numeric(pd.Series(values), errors="coerce").dropna()
    count = len(measurements)
    mean = float(measurements.mean()) if count else None
    overall_sigma = float(measurements.std(ddof=1)) if count > 1 else None
    moving_ranges = measurements.diff().abs().dropna()
    sigma_within = (
        float(moving_ranges.mean() / MOVING_RANGE_D2) if not moving_ranges.empty else None
    )
    if mean is not None and sigma_within is not None and sigma_within > 0:
        ucl = mean + 3 * sigma_within
        lcl = mean - 3 * sigma_within
    else:
        ucl = lcl = None

    out_of_control = (
        int(((measurements > ucl) | (measurements < lcl)).sum())
        if ucl is not None and lcl is not None
        else None
    )
    return {
        "count": count,
        "mean": mean,
        "overall_sigma": overall_sigma,
        "sigma_within": sigma_within,
        "ucl": ucl,
        "lcl": lcl,
        "out_of_control": out_of_control,
    }


def calculate_capability(
    metrics: dict[str, float | int | None], lsl: float, usl: float
) -> dict[str, float | None]:
    if lsl >= usl:
        raise ValueError("LSL은 USL보다 작아야 합니다.")

    mean = metrics["mean"]
    sigma_within = metrics["sigma_within"]
    overall_sigma = metrics["overall_sigma"]
    cp = cpk = pp = ppk = None

    if mean is not None and sigma_within is not None and sigma_within > 0:
        cp = (usl - lsl) / (6 * sigma_within)
        cpk = min(usl - mean, mean - lsl) / (3 * sigma_within)
    if mean is not None and overall_sigma is not None and overall_sigma > 0:
        pp = (usl - lsl) / (6 * overall_sigma)
        ppk = min(usl - mean, mean - lsl) / (3 * overall_sigma)
    return {"cp": cp, "cpk": cpk, "pp": pp, "ppk": ppk}

