import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from video_analysis import (  # noqa: E402
    extract_can_overlay,
    find_tesseract,
    is_motion_measurements_csv,
    parse_can_overlay,
    read_motion_csv,
    write_can_overlay_csv,
)


def test_can_overlay_parser_requires_a_complete_dlc_payload():
    text = (
        "Timestamp: 12.345 ID: 0350 000 DLC: 2 05 28 R\n"
        "Timestamp: 12.346 ID: 0350 000 DLC: 2 05 R"
    )

    assert parse_can_overlay(text, 0.0) == [(12.345, "0350", 2, ["05", "28"])]


def test_motion_csv_summary_and_upload_detection(tmp_path):
    motion_csv = tmp_path / "video_frames.csv"
    motion_csv.write_text(
        "frame,timestamp_seconds,changed_pixels_percent,motion_detected\n"
        "1,0,0.0,False\n2,0.1,5.0,True\n",
        encoding="utf-8",
    )

    frame_df, summary, duration = read_motion_csv(motion_csv)

    assert len(frame_df) == 2
    assert summary == {
        "frames": 2,
        "motion_transitions": 1,
        "average_changed_pixels_percent": 2.5,
    }
    assert duration == pytest.approx(0.2)
    assert is_motion_measurements_csv(motion_csv)


def test_ocr_csv_does_not_invent_attack_labels(tmp_path):
    output = tmp_path / "recognized.csv"
    write_can_overlay_csv(output, [(1.0, "0350", 2, ["05", "28"])])

    assert output.read_text(encoding="utf-8").strip() == "1.000000,0350,2,05,28"
    assert not is_motion_measurements_csv(output)


def test_tesseract_uses_the_standard_windows_install_folder(tmp_path, monkeypatch):
    executable = tmp_path / "Tesseract-OCR" / "tesseract.exe"
    executable.parent.mkdir()
    executable.touch()
    monkeypatch.setattr("video_analysis.shutil.which", lambda name: None)
    monkeypatch.setattr("video_analysis.os.name", "nt")
    monkeypatch.setenv("ProgramFiles", str(tmp_path))

    assert find_tesseract() == str(executable)


def test_demo_clip_ocr_and_streamlit_page():
    video = Path(__file__).resolve().parents[1] / "data" / "demo" / "can_overlay_demo.mp4"
    if find_tesseract() is None:
        pytest.skip("Tesseract OCR is not installed")
    records = extract_can_overlay(video)
    assert len(records) == 5

    app_path = Path(__file__).resolve().parents[1] / "streamlit_app.py"
    app = AppTest.from_file(app_path, default_timeout=20).run()
    assert not app.exception
    assert app.title[0].value == "CANGuard video and CAN analysis"
    assert app.file_uploader(key="motion_csv_upload").label == (
        "Upload a motion measurements CSV (optional)"
    )
    assert app.file_uploader(key="can_upload").label == (
        "Upload a labeled CAN traffic CSV (optional)"
    )
