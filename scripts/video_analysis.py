"""Video motion measurement and visible CAN-overlay OCR helpers."""

import csv
import os
import re
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pandas as pd


MOTION_COLUMNS = {
    "frame",
    "timestamp_seconds",
    "changed_pixels_percent",
    "motion_detected",
}
CAN_OVERLAY_RECORD = re.compile(
    r"(?:Timestamp:\s*(?P<timestamp>\d+(?:\.\d+)?)\s+)?"
    r"ID:\s*(?:0x)?(?P<can_id>[0-9a-f]{1,8})\s+"
    r"(?:000\s+)?DLC:\s*(?P<dlc>[0-8])(?P<data>(?:\s+[0-9a-f]{2}){0,8})",
    re.IGNORECASE,
)


def parse_can_overlay(text: str, frame_time: float) -> list[tuple[float, str, int, list[str]]]:
    records = []
    for match in CAN_OVERLAY_RECORD.finditer(text):
        dlc = int(match.group("dlc"))
        data = [byte.upper() for byte in match.group("data").split()]
        if len(data) != dlc:
            continue
        timestamp = match.group("timestamp")
        records.append((
            float(timestamp) if timestamp is not None else frame_time,
            match.group("can_id").upper(),
            dlc,
            data,
        ))
    return records


def find_tesseract() -> str | None:
    executable = shutil.which("tesseract")
    if executable:
        return executable
    if os.name == "nt":
        candidate = (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Tesseract-OCR"
            / "tesseract.exe"
        )
        if candidate.is_file():
            return str(candidate)
    return None


def extract_can_overlay(video: str | Path) -> list[tuple[float, str, int, list[str]]]:
    tesseract = find_tesseract()
    if not tesseract:
        raise RuntimeError(
            "Tesseract OCR is required. Install it, add it to PATH, or use the standard "
            "C:\\Program Files\\Tesseract-OCR location."
        )

    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        capture.release()
        raise ValueError(f"Could not open video file: {video}")

    fps = capture.get(cv2.CAP_PROP_FPS)
    sample_every = max(1, round(fps)) if fps and fps > 0 else 30
    records = []
    seen = set()
    frame_index = 0
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if frame_index % sample_every == 0:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                enlarged = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                _, prepared = cv2.threshold(
                    enlarged, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU
                )
                encoded_ok, encoded = cv2.imencode(".png", prepared)
                if not encoded_ok:
                    raise RuntimeError("Could not prepare a video frame for OCR.")
                try:
                    run = subprocess.run(
                        [tesseract, "stdin", "stdout", "--psm", "6"],
                        input=encoded.tobytes(),
                        capture_output=True,
                        timeout=20,
                    )
                except subprocess.TimeoutExpired as error:
                    raise RuntimeError("Tesseract OCR timed out on a video frame.") from error
                if run.returncode:
                    details = run.stderr.decode("utf-8", errors="replace").strip()
                    raise RuntimeError(f"Tesseract OCR failed: {details or run.returncode}")

                frame_time = frame_index / fps if fps and fps > 0 else float(frame_index)
                for record in parse_can_overlay(
                    run.stdout.decode("utf-8", errors="replace"), frame_time
                ):
                    key = (record[0], record[1], record[2], tuple(record[3]))
                    if key not in seen:
                        seen.add(key)
                        records.append(record)
            frame_index += 1
    finally:
        capture.release()
    return records


def write_can_overlay_csv(path: str | Path, records: list[tuple[float, str, int, list[str]]]) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        for timestamp, can_id, dlc, data in records:
            # OCR cannot determine attack labels; keep the resulting frames unlabeled.
            writer.writerow((f"{timestamp:.6f}", can_id, dlc, *data))


def is_motion_measurements_csv(path: str | Path) -> bool:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        headers = next(csv.reader(handle), [])
    return MOTION_COLUMNS.issubset({header.strip() for header in headers})


def analyze_video_to_csv(video: str | Path, output_csv: str | Path):
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        capture.release()
        raise ValueError(f"Could not open video file: {video}")

    fps = capture.get(cv2.CAP_PROP_FPS)
    previous = None
    frames = 0
    try:
        with Path(output_csv).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("frame", "timestamp_seconds", "changed_pixels_percent", "motion_detected"))
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                frames += 1
                gray = cv2.cvtColor(
                    cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA),
                    cv2.COLOR_BGR2GRAY,
                )
                if previous is None:
                    changed_percent = 0.0
                    motion_detected = False
                else:
                    changed = cv2.countNonZero(
                        cv2.inRange(cv2.absdiff(gray, previous), 25, 255)
                    )
                    changed_percent = changed * 100.0 / gray.size
                    motion_detected = changed_percent >= 5.0
                timestamp = (frames - 1) / fps if fps and fps > 0 else None
                writer.writerow((
                    frames,
                    f"{timestamp:.6f}" if timestamp is not None else "",
                    f"{changed_percent:.4f}",
                    int(motion_detected),
                ))
                previous = gray
    finally:
        capture.release()

    if not frames:
        raise ValueError("No video frames could be decoded.")
    frame_df, summary, duration = read_motion_csv(output_csv)
    return frame_df, summary, duration


def read_motion_csv(path: str | Path):
    frame_df = pd.read_csv(path)
    missing = MOTION_COLUMNS.difference(frame_df.columns)
    if missing:
        raise ValueError(f"Motion CSV is missing columns: {', '.join(sorted(missing))}")
    if frame_df.empty:
        raise ValueError("Motion CSV contains no frame measurements.")

    for column in ("frame", "changed_pixels_percent"):
        frame_df[column] = pd.to_numeric(frame_df[column], errors="raise")
    if not np.isfinite(frame_df[["frame", "changed_pixels_percent"]].to_numpy()).all():
        raise ValueError("Motion CSV contains non-finite frame measurements.")

    motion = frame_df["motion_detected"].astype(str).str.strip().str.lower()
    if not motion.isin({"true", "false", "1", "0"}).all():
        raise ValueError("Motion CSV contains invalid motion_detected values.")
    frame_df["motion_detected"] = motion.isin({"true", "1"})

    raw_timestamps = frame_df["timestamp_seconds"]
    timestamps = pd.to_numeric(raw_timestamps, errors="coerce")
    invalid_timestamps = (
        timestamps.isna()
        & raw_timestamps.notna()
        & raw_timestamps.astype(str).str.strip().ne("")
    )
    if invalid_timestamps.any():
        raise ValueError("Motion CSV contains invalid timestamp_seconds values.")

    valid_timestamps = timestamps.dropna()
    intervals = valid_timestamps.diff()
    intervals = intervals[intervals > 0]
    duration = (
        float(valid_timestamps.max() + intervals.median())
        if not valid_timestamps.empty and not intervals.empty
        else float(valid_timestamps.max()) if not valid_timestamps.empty else None
    )
    summary = {
        "frames": len(frame_df),
        "motion_transitions": int(frame_df["motion_detected"].sum()),
        "average_changed_pixels_percent": float(frame_df["changed_pixels_percent"].mean()),
    }
    return frame_df, summary, duration
