import csv
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from video_analysis import (  # noqa: E402
    analyze_video_to_csv,
    extract_can_overlay,
    is_motion_measurements_csv,
    read_motion_csv,
    write_can_overlay_csv,
)

TRAINING_CSV = ROOT / "data" / "demo_train.csv"
VALIDATION_CSV = ROOT / "data" / "demo_validation.csv"

st.set_page_config(page_title="CANGuard video and CAN analysis", layout="wide")
st.title("CANGuard video and CAN analysis")
st.caption(
    "Measure motion in a driving video, extract visible CAN rows with OCR, "
    "or analyze previously exported CSV files."
)

with st.sidebar:
    st.header("CAN detection")
    mode = st.selectbox("Pipeline", ("sequential", "pool-window", "pool-id", "pipeline"))
    window_ms = st.number_input("Window (ms)", min_value=1, value=100, step=1)
    workers = st.number_input("Workers", min_value=1, max_value=64, value=4, step=1)
    queue_capacity = st.number_input(
        "Queue capacity", min_value=1, max_value=65536, value=16, step=1
    )
    ocr_enabled = st.toggle(
        "Extract visible CAN rows from video",
        value=True,
        help="Requires Tesseract OCR. OCR rows are left unlabeled for evaluation.",
    )
    st.caption(
        "CAN intrusion detection uses the bundled demo training and validation captures. "
        "Labeled CAN uploads are required for meaningful precision/recall metrics."
    )


def canguard_binary() -> Path | None:
    executable = "canguard.exe" if sys.platform == "win32" else "canguard"
    candidates = (ROOT / "build" / executable, ROOT / "build" / "Release" / executable)
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def run_can_analysis(
    input_csv: Path,
    output_dir: Path,
    detection_mode: str,
    duration_ms: int,
    worker_count: int,
    capacity: int,
) -> str:
    binary = canguard_binary()
    if binary is None:
        raise RuntimeError("CANGuard executable not found. Build the project first.")
    if not TRAINING_CSV.is_file() or not VALIDATION_CSV.is_file():
        raise FileNotFoundError("Bundled demo training or validation data is missing.")

    command = [
        str(binary),
        "run-auto",
        str(TRAINING_CSV),
        str(VALIDATION_CSV),
        str(input_csv),
        str(output_dir),
        str(duration_ms),
        detection_mode,
    ]
    if detection_mode != "sequential":
        command.extend((str(worker_count), str(capacity)))
    run = subprocess.run(
        command,
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=600,
    )
    if run.returncode:
        raise RuntimeError(run.stderr.strip() or f"CANGuard exited with {run.returncode}.")
    return run.stdout.strip()


def count_csv_rows(path: Path) -> int:
    with path.open(newline="", encoding="utf-8") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def show_can_report(report_dir: Path, stdout: str, can_csv: Path) -> None:
    metrics = pd.read_csv(report_dir / "metrics.csv").iloc[0]
    benchmark = pd.read_csv(report_dir / "benchmarks.csv").iloc[0]
    alert_count = count_csv_rows(report_dir / "alerts.csv")
    labeled_windows = sum(int(metrics[name]) for name in ("tp", "fp", "tn", "fn"))
    has_labeled_metrics = labeled_windows > 0

    st.subheader("CAN intrusion detection")
    result_columns = st.columns(5)
    for column, label, key in zip(
        result_columns,
        ("Precision", "Recall", "F1", "False-positive rate"),
        ("precision", "recall", "f1", "false_positive_rate"),
    ):
        value = metrics[key]
        column.metric(
            label,
            f"{float(value):.6f}" if has_labeled_metrics and pd.notna(value) else "Unavailable",
        )
    result_columns[4].metric("Alerts", f"{alert_count:,}")

    st.caption(
        f"Processed {int(benchmark['frames']):,} CAN frames in "
        f"{float(benchmark['runtime_s']):.3f} s "
        f"({float(benchmark['messages_per_s']):,.0f} messages/s)."
    )
    if not has_labeled_metrics:
        st.info(
            f"No labeled test windows were available ({int(metrics['unlabeled']):,} unlabeled). "
            "Predictions and alerts are shown, but precision, recall, and F1 cannot be measured."
        )

    if alert_count:
        alerts = pd.read_csv(report_dir / "alerts.csv", nrows=100)
        st.write(f"First {len(alerts):,} of {alert_count:,} flagged CAN windows")
        st.dataframe(
            alerts,
            hide_index=True,
            width="stretch",
            alt="CAN windows flagged by CANGuard and the reasons for each alert",
        )
    else:
        st.success("No CAN windows were flagged.")

    quality = pd.read_csv(report_dir / "data_quality.csv")
    if not quality.empty:
        with st.expander("CAN input quality issues"):
            st.dataframe(
                quality,
                hide_index=True,
                width="stretch",
                alt="Malformed or out-of-order rows in the CAN input",
            )
    with st.expander("CANGuard run details"):
        st.code(stdout or "No console output.")
    st.download_button(
        "Download CAN CSV used for analysis",
        data=can_csv.read_bytes(),
        file_name=can_csv.name,
        mime="text/csv",
        key="download-can-csv",
    )


video_upload = st.file_uploader(
    "Upload a driving video (optional)",
    type=["mp4", "hevc", "avi", "mov", "mkv", "webm"],
    key="video_upload",
)
motion_upload = st.file_uploader(
    "Upload a motion measurements CSV (optional)",
    type=["csv"],
    key="motion_csv_upload",
    help="Re-upload a previously downloaded motion CSV to review its summary and timeline.",
)
can_upload = st.file_uploader(
    "Upload a labeled CAN traffic CSV (optional)",
    type=["csv"],
    key="can_upload",
    help=(
        "HCRL-style CAN rows with timestamp, ID, DLC, data bytes, and optional R/T label. "
        "Do not upload the motion measurements CSV here."
    ),
)
st.caption(
    "Motion CSVs contain video frame measurements, not CAN traffic. A video produces CAN "
    "data only when complete CAN rows are visible in its frames."
)

if video_upload is not None:
    st.video(video_upload.getvalue(), alt=f"Uploaded video: {video_upload.name}")
if video_upload is not None and motion_upload is not None:
    st.warning("The uploaded video takes priority; the uploaded motion CSV is ignored.")

if st.button(
    "Analyze video / uploaded CSVs",
    type="primary",
    disabled=video_upload is None and motion_upload is None and can_upload is None,
    key="analyze",
):
    with tempfile.TemporaryDirectory(prefix="canguard-streamlit-") as temp_dir:
        working = Path(temp_dir)
        video_path = None
        if video_upload is not None:
            video_path = working / (Path(video_upload.name).name or "uploaded-video.mp4")
            video_path.write_bytes(video_upload.getvalue())

        can_csv = None
        if can_upload is not None:
            can_csv = working / "uploaded-can.csv"
            can_csv.write_bytes(can_upload.getvalue())
            if is_motion_measurements_csv(can_csv):
                st.error(
                    "This is a motion measurements CSV, not CAN traffic. Upload it in the "
                    "motion CSV field; use a CAN-format capture here."
                )
                st.stop()

        frame_df = None
        motion_csv = None
        summary = None
        duration = None
        ocr_records = []
        can_report = None
        can_stdout = ""

        with st.status("Analyzing uploaded data", expanded=True) as status:
            if video_path is not None:
                status.write("Measuring motion in the video")
                motion_csv = working / "video_frames.csv"
                try:
                    frame_df, summary, duration = analyze_video_to_csv(
                        video_path, motion_csv
                    )
                except (OSError, ValueError, cv2.error) as error:
                    status.update(label="Video analysis failed", state="error")
                    st.error(f"The video could not be analyzed: {error}")
                    st.stop()
            elif motion_upload is not None:
                motion_csv = working / "uploaded-motion.csv"
                motion_csv.write_bytes(motion_upload.getvalue())
                try:
                    frame_df, summary, duration = read_motion_csv(motion_csv)
                except (OSError, ValueError, pd.errors.ParserError) as error:
                    status.update(label="Motion CSV analysis failed", state="error")
                    st.error(f"The motion CSV could not be analyzed: {error}")
                    st.stop()

            if video_path is not None and ocr_enabled and can_csv is None:
                status.write("Extracting visible CAN rows with Tesseract OCR")
                try:
                    ocr_records = extract_can_overlay(video_path)
                except (OSError, RuntimeError, ValueError, cv2.error) as error:
                    st.warning(f"CAN overlay OCR was unavailable: {error}")
                if ocr_records:
                    can_csv = working / "recognized_can.csv"
                    write_can_overlay_csv(can_csv, ocr_records)

            if can_csv is not None:
                status.write("Running CAN intrusion detection")
                results_root = ROOT / "results"
                results_root.mkdir(exist_ok=True)
                can_report = Path(tempfile.mkdtemp(prefix="video-can-", dir=results_root))
                try:
                    can_stdout = run_can_analysis(
                        can_csv,
                        can_report,
                        mode,
                        int(window_ms),
                        int(workers),
                        int(queue_capacity),
                    )
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                    status.update(label="CAN analysis failed", state="error")
                    st.error(f"CANGuard could not analyze the CAN CSV: {error}")
                    st.stop()

            status.update(label="Analysis complete", state="complete")

        if frame_df is not None and summary is not None:
            st.subheader("Motion summary")
            columns = st.columns(4)
            columns[0].metric("Decoded frames", f"{summary['frames']:,}")
            columns[1].metric("Motion transitions", f"{summary['motion_transitions']:,}")
            columns[2].metric(
                "Average changed pixels",
                f"{summary['average_changed_pixels_percent']:.2f}%",
            )
            columns[3].metric(
                "Approximate duration",
                f"{duration:.2f} s" if duration is not None else "Unknown",
            )
            st.line_chart(
                frame_df.set_index("frame")[["changed_pixels_percent"]],
                alt="Frame-by-frame changed pixels in the analyzed video",
            )
            st.dataframe(
                frame_df,
                hide_index=True,
                width="stretch",
                alt="Frame-by-frame measurements of motion in the video",
            )
            st.download_button(
                "Download motion CSV",
                data=motion_csv.read_bytes(),
                file_name="video_frames.csv",
                mime="text/csv",
                key="download-motion-csv",
            )

        if ocr_records:
            st.success(f"OCR recognized {len(ocr_records):,} complete CAN rows.")
        elif video_path is not None and ocr_enabled and can_upload is None:
            st.info("No complete CAN rows were recognized in the video.")

        if can_report is not None and can_csv is not None:
            show_can_report(can_report, can_stdout, can_csv)
        elif frame_df is not None:
            st.info(
                "Motion analysis is complete. Upload a CAN-format CSV or provide a video "
                "with visible CAN frame text to run CAN intrusion detection."
            )
