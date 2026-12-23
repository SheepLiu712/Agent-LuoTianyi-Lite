"""头像裁剪：EXIF 转置坐标、严格整数校验与受限解码/PNG 编码。"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from agentluo_lite.infrastructure.storage.media import MediaError

MAX_AVATAR_BYTES = 30 * 1024 * 1024
_CROP_KEYS = {"x", "y", "size"}


def validate_crop_shape(crop: Any) -> dict[str, int]:
    if not isinstance(crop, dict) or set(crop) != _CROP_KEYS:
        raise MediaError("裁剪参数必须且只能包含 x、y、size")
    values: dict[str, int] = {}
    for key in ("x", "y", "size"):
        value = crop[key]
        if type(value) is not int:
            raise MediaError("裁剪参数必须是整数")
        values[key] = value
    if values["size"] <= 0:
        raise MediaError("裁剪边长必须为正整数")
    if values["x"] < 0 or values["y"] < 0:
        raise MediaError("裁剪起点不能为负数")
    return values


def validate_crop_bounds(crop: dict[str, int], width: int, height: int) -> None:
    if crop["x"] + crop["size"] > width or crop["y"] + crop["size"] > height:
        raise MediaError("裁剪范围超出图片尺寸")


def read_bounded(path: Path) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise MediaError("头像文件不存在") from exc
    if size > MAX_AVATAR_BYTES:
        raise MediaError("图片文件过大（超过 30MB）")
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_AVATAR_BYTES + 1)
    except OSError as exc:
        raise MediaError("头像文件无法读取") from exc
    if len(data) > MAX_AVATAR_BYTES:
        raise MediaError("图片文件过大（超过 30MB）")
    return data


def _crop_png(image: Image.Image, spec: dict[str, int]) -> tuple[bytes, int, int]:
    validate_crop_bounds(spec, image.width, image.height)
    cropped = image.crop((spec["x"], spec["y"], spec["x"] + spec["size"], spec["y"] + spec["size"]))
    if cropped.mode not in ("RGB", "RGBA", "L", "LA"):
        cropped = cropped.convert("RGBA" if "A" in cropped.getbands() else "RGB")
    buffer = io.BytesIO()
    cropped.save(buffer, format="PNG")
    return buffer.getvalue(), spec["size"], spec["size"]


def render_avatar_crop(data: bytes, crop: Any) -> tuple[bytes, int, int]:
    """在 EXIF 转置后的像素坐标中裁剪方形并编码 PNG，返回 (字节, 宽, 高)。"""
    spec = validate_crop_shape(crop)
    if len(data) > MAX_AVATAR_BYTES:
        raise MediaError("图片文件过大（超过 30MB）")
    if not data:
        raise MediaError("图片数据为空")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as source:
            max_pixels = Image.MAX_IMAGE_PIXELS
            if max_pixels is not None and source.width * source.height > max_pixels:
                raise MediaError("图片尺寸过大")
            image = ImageOps.exif_transpose(source)
            image.load()
            return _crop_png(image, spec)
    except MediaError:
        raise
    except Image.DecompressionBombError as exc:
        raise MediaError("图片尺寸过大") from exc
    except Exception as exc:  # noqa: BLE001
        raise MediaError("无法识别的图片文件") from exc
