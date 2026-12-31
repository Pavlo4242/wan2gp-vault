"""Metadata reader and normalizer for WanGP-2 generated media files."""
from __future__ import annotations

import json
import os
import struct
from pathlib import Path
from typing import Any

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac"}
MODEL_3D_EXTS = {".glb", ".gltf", ".obj", ".ply"}
ALL_MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | MODEL_3D_EXTS

# Field groups exposed for selective reuse into WanGP's Media Generator form.
REUSE_FIELD_GROUPS: dict[str, list[str]] = {
    "prompt": ["prompt"],
    "alt_prompt": ["alt_prompt", "negative_prompt"],
    "seed": ["seed"],
    "model": ["model_type", "model_filename", "base_model_type"],
    "loras": ["activated_loras", "loras_multipliers"],
    "resolution": ["resolution", "video_length", "duration_seconds", "fps", "image_mode"],
    "sampling": [
        "num_inference_steps",
        "guidance_scale",
        "alt_guidance_scale",
        "audio_guidance_scale",
        "flow_shift",
        "sample_solver",
        "embedded_guidance_scale",
        "temperature",
        "top_p",
        "top_k",
        "repetition_penalty",
    ],
    "custom": ["custom_settings"],
}


def detect_kind(path: str | Path) -> str | None:
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in MODEL_3D_EXTS:
        return "3d"
    return None


def _read_wav_json_streaming(path: str, fourcc: bytes = b"json") -> dict[str, Any] | None:
    """Read a custom RIFF chunk from a WAV file by seeking past unrelated chunks."""
    try:
        with open(path, "rb") as fh:
            header = fh.read(12)
            if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return None
            file_size = os.fstat(fh.fileno()).st_size
            pos = 12
            while pos + 8 <= file_size:
                fh.seek(pos)
                chunk_hdr = fh.read(8)
                if len(chunk_hdr) < 8:
                    break
                cid = chunk_hdr[:4]
                size = struct.unpack_from("<I", chunk_hdr, 4)[0]
                if cid == fourcc:
                    if size > 16 * 1024 * 1024:
                        return None
                    payload = fh.read(size)
                    text = payload.decode("utf-8", errors="replace").replace("\ufeff", "").rstrip("\0").strip()
                    if not text:
                        return None
                    parsed = json.loads(text)
                    return parsed if isinstance(parsed, dict) else None
                pos += 8 + size + (size & 1)
    except (OSError, ValueError, struct.error, json.JSONDecodeError):
        return None
    return None


def _read_sidecar_json(path: str) -> dict[str, Any] | None:
    sidecar = Path(path).with_suffix(".json")
    if not sidecar.is_file():
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _has_wangp_marker(data: Any) -> bool:
    return isinstance(data, dict) and (
        (isinstance(data.get("type"), str) and "WanGP" in data["type"])
        or "prompt" in data
        or "model_type" in data
    )


def read_raw_metadata(path: str, kind: str | None = None) -> dict[str, Any] | None:
    """Extract raw WanGP settings dict using WanGP's own readers plus fast WAV streaming."""
    media_kind = kind or detect_kind(path)
    if not media_kind:
        return None

    # Use seeking WAV reader first to avoid reading large audio payloads into RAM.
    if Path(path).suffix.lower() == ".wav":
        wav_meta = _read_wav_json_streaming(path)
        if _has_wangp_marker(wav_meta):
            return wav_meta
        sidecar = _read_sidecar_json(path)
        if _has_wangp_marker(sidecar):
            return sidecar

    try:
        from shared.utils.media_settings import read_media_settings

        meta = read_media_settings(path, media_kind)
        if isinstance(meta, dict):
            return meta
    except Exception:
        pass

    sidecar = _read_sidecar_json(path)
    if isinstance(sidecar, dict):
        return sidecar
    return None


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _to_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def _format_loras(raw: dict[str, Any]) -> tuple[list[dict[str, str]], str]:
    loras = raw.get("activated_loras") or []
    if not isinstance(loras, list):
        return [], ""
    mult_str = str(raw.get("loras_multipliers") or "").strip()
    mult_tokens = mult_str.split() if mult_str else []
    items: list[dict[str, str]] = []
    names: list[str] = []
    for idx, entry in enumerate(loras):
        name = os.path.basename(str(entry)) if entry else ""
        if not name:
            continue
        mult = mult_tokens[idx] if idx < len(mult_tokens) else ""
        items.append({"name": str(entry), "label": name, "multiplier": mult})
        names.append(name)
    return items, " ".join(names)


def _extract_prompt(raw: dict[str, Any]) -> str:
    val = raw.get("prompt")
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        return "\n".join(str(x) for x in val if x is not None)
    return ""


def _extract_alt_prompt(raw: dict[str, Any]) -> str:
    for key in ("negative_prompt", "alt_prompt"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def normalize_metadata(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Produce a flat, searchable summary alongside the raw settings payload."""
    if not isinstance(raw, dict):
        return {
            "has_metadata": False,
            "is_wangp": False,
            "prompt": "",
            "alt_prompt": "",
            "seed": "",
            "model_type": "",
            "model_label": "",
            "resolution": "",
            "steps": None,
            "cfg": None,
            "fps": None,
            "frames": None,
            "duration_s": None,
            "gen_time_s": None,
            "created_at": "",
            "loras": [],
            "loras_text": "",
            "loras_multipliers": "",
            "raw": None,
        }

    loras, loras_text = _format_loras(raw)
    model_type = str(raw.get("model_type") or raw.get("base_model_type") or "").strip()
    model_label = model_type or str(raw.get("model_filename") or "").strip()
    seed_val = raw.get("seed")
    seed_str = "" if seed_val is None or seed_val == "" else str(seed_val)
    type_str = str(raw.get("type") or "")
    is_wangp = "WanGP" in type_str or bool(model_type)

    cfg_val = raw.get("guidance_scale")
    if cfg_val is None:
        cfg_val = raw.get("temperature")

    created = str(raw.get("creation_date") or raw.get("creation_timestamp") or "").strip()
    duration_s = _to_float(raw.get("duration_seconds"))
    frames = _to_int(raw.get("video_length"))
    fps = _to_float(raw.get("fps"))
    if duration_s is None and frames and fps and fps > 0:
        duration_s = round(frames / fps, 2)

    return {
        "has_metadata": True,
        "is_wangp": is_wangp,
        "prompt": _extract_prompt(raw),
        "alt_prompt": _extract_alt_prompt(raw),
        "seed": seed_str,
        "model_type": model_type,
        "model_label": model_label,
        "resolution": str(raw.get("resolution") or "").strip(),
        "steps": _to_int(raw.get("num_inference_steps")),
        "cfg": _to_float(cfg_val),
        "fps": fps,
        "frames": frames,
        "duration_s": duration_s,
        "gen_time_s": _to_float(raw.get("generation_time")),
        "created_at": created,
        "loras": loras,
        "loras_text": loras_text,
        "loras_multipliers": str(raw.get("loras_multipliers") or "").strip(),
        "raw": raw,
    }


def extract_selected_fields(raw: dict[str, Any], groups: list[str]) -> dict[str, Any]:
    """Build a minimal dict containing only the requested reusable field groups."""
    selected: dict[str, Any] = {}
    for group in groups:
        keys = REUSE_FIELD_GROUPS.get(group)
        if not keys:
            continue
        for key in keys:
            if key in raw:
                selected[key] = raw[key]
    return selected
