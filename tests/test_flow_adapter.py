"""Pruebas de validación temprana, limpieza de prompts y modelos Flow."""

from __future__ import annotations

from pathlib import Path

import pytest

from veoai_auto.core.errors import ValidationError
from veoai_auto.flow.adapter import (
    AspectRatio,
    ImageRequest,
    VideoMode,
    VideoRequest,
    strip_ar_flags,
    validate_image_file,
)


def test_strip_ar_flags_and_request_cleaning(tmp_path: Path) -> None:
    assert strip_ar_flags("Un robot en Marte --ar 16:9   iluminado") == "Un robot en Marte iluminado"

    req = ImageRequest(
        prompt="Retrato cinemático --ar 9:16",
        output_path=tmp_path / "out.png",
        aspect_ratio=AspectRatio.PORTRAIT,
    )
    assert req.prompt == "Retrato cinemático"


def test_validate_image_file_errors(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        validate_image_file(tmp_path / "missing.png")

    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("hello", encoding="utf-8")
    with pytest.raises(ValidationError):
        validate_image_file(bad_ext)

    empty_png = tmp_path / "empty.png"
    empty_png.write_bytes(b"")
    with pytest.raises(ValidationError):
        validate_image_file(empty_png)

    valid_png = tmp_path / "ok.png"
    valid_png.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert validate_image_file(valid_png) == valid_png.resolve()


def test_video_request_effective_mode_mixed(tmp_path: Path) -> None:
    s_frame = tmp_path / "start.png"
    e_frame = tmp_path / "end.png"
    s_frame.write_bytes(b"png")
    e_frame.write_bytes(b"png")

    req_start_only = VideoRequest(
        prompt="Cámara lenta",
        output_path=tmp_path / "v1.mp4",
        video_mode=VideoMode.MIXED,
        start_frame=s_frame,
    )
    assert req_start_only.effective_mode() == VideoMode.FAST
    assert req_start_only.resolved_model_name() == "Veo 3.1 - Lite"

    req_start_end = VideoRequest(
        prompt="Transición fluida",
        output_path=tmp_path / "v2.mp4",
        video_mode=VideoMode.MIXED,
        start_frame=s_frame,
        end_frame=e_frame,
    )
    assert req_start_end.effective_mode() == VideoMode.STANDARD
    assert req_start_end.resolved_model_name() == "Omni 1.2 Flash"
    assert req_start_end.resolution.value == "1080p"

    # Modelos deprecados o próximos a ser removidos deben ser rechazados
    for deprecated in ("Veo 3.1 - Quality", "Veo 3.1 - Fast", "Omni 1.1 Flash"):
        with pytest.raises(ValueError):
            VideoRequest(
                prompt="Test",
                output_path=tmp_path / "bad.mp4",
                model_name=deprecated,
            )

    with pytest.raises(ValueError):
        ImageRequest(
            prompt="Test",
            output_path=tmp_path / "bad.png",
            model_name="Imagen 2",
        )


def test_cleanup_stale_profile_lock(tmp_path: Path, monkeypatch) -> None:
    from veoai_auto.flow.playwright_flow import cleanup_stale_profile_lock

    prof = tmp_path / "profile_acc1"
    prof.mkdir()
    lock_file = prof / "SingletonLock"
    lock_file.symlink_to("macbook-12345")
    socket_file = prof / "SingletonSocket"
    socket_file.write_text("", encoding="utf-8")

    # Si un proceso activo usa el perfil, no se deben borrar los locks
    monkeypatch.setattr("veoai_auto.flow.playwright_flow._is_profile_in_use", lambda _p: True)
    cleanup_stale_profile_lock(str(prof))
    assert lock_file.is_symlink()
    assert socket_file.exists()

    # Si no hay proceso activo, los locks huérfanos se eliminan
    monkeypatch.setattr("veoai_auto.flow.playwright_flow._is_profile_in_use", lambda _p: False)
    cleanup_stale_profile_lock(str(prof))
    assert not lock_file.exists() and not lock_file.is_symlink()
    assert not socket_file.exists()

