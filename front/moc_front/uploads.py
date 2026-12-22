"""Photo uploads and zip import for personal sites.

Photos lose their location data (EXIF, XMP, comments) before they are stored.
A zip replaces the draft. Nothing here creates a link: every stored file is a
regular file, and a path only reaches disk after sites.safe_path or the same
name rules accepted it.
"""

from __future__ import annotations

import io
import lzma
import os
import re
import secrets
import shutil
import stat
import struct
import zipfile
import zlib

from . import sites
from .sites import SERVED_TYPES, SiteError

MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
_CHUNK = 64 * 1024

HEIC_MESSAGE = (
    "This photo is in HEIC format. On iPhone, choose Most Compatible in "
    "Settings, Camera, Formats, or export it as JPEG."
)
_BAD_PHOTO = "That file is not a photo this site can use. Use JPEG, PNG, GIF or WebP."
_DAMAGED = "That photo looks damaged."
_UNREADABLE = "This photo could not be read."

_EXT_KIND = {
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".png": "png",
    ".gif": "gif",
    ".webp": "webp",
}


# ------------------------------------------------------------------ sniffing


def _sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1"):
        return "heic"
    return None


# ------------------------------------------------------------- image sizes


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xD9:
            return None
        (length,) = struct.unpack(">H", data[i + 2 : i + 4])
        if marker in range(0xC0, 0xD0) and marker not in (0xC4, 0xC8, 0xCC):
            if i + 9 > n:
                return None
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return (w, h) if w and h else None
        if marker == 0xDA:
            return None
        i += 2 + length
    return None


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return (w, h) if w and h else None


def _gif_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 10:
        return None
    w, h = struct.unpack("<HH", data[6:10])
    return (w, h) if w and h else None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30:
        return None
    tag = data[12:16]
    if tag == b"VP8X":
        w = int.from_bytes(data[24:27], "little") + 1
        h = int.from_bytes(data[27:30], "little") + 1
        return (w, h)
    if tag == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        w, h = struct.unpack("<HH", data[26:30])
        w &= 0x3FFF
        h &= 0x3FFF
        return (w, h) if w and h else None
    if tag == b"VP8L" and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    return None


def image_size(data: bytes) -> tuple[int, int] | None:
    """Return (width, height) of a JPEG, PNG, GIF or WebP, or None."""
    try:
        kind = _sniff(data)
        if kind == "jpeg":
            return _jpeg_size(data)
        if kind == "png":
            return _png_size(data)
        if kind == "gif":
            return _gif_size(data)
        if kind == "webp":
            return _webp_size(data)
    except (struct.error, IndexError):
        return None
    return None


# ------------------------------------------------------- metadata removal


def _strip_jpeg(data: bytes) -> bytes:
    out = bytearray(b"\xff\xd8")
    i = 2
    n = len(data)
    while True:
        if i + 2 > n:
            raise SiteError(_UNREADABLE)
        if data[i] != 0xFF:
            raise SiteError(_DAMAGED)
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xD9:
            out += data[i : i + 2]
            return bytes(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:
            out += data[i : i + 2]
            i += 2
            continue
        if i + 4 > n:
            raise SiteError(_DAMAGED)
        (length,) = struct.unpack(">H", data[i + 2 : i + 4])
        end = i + 2 + length
        if length < 2 or end > n:
            raise SiteError(_DAMAGED)
        if marker == 0xDA:
            # Start of scan: keep the header, then walk the compressed data
            # up to the next real marker (more segments, or the end).
            out += data[i:end]
            j = end
            while j < n:
                if data[j] == 0xFF and j + 1 < n:
                    nxt = data[j + 1]
                    if nxt == 0xFF:
                        j += 1
                        continue
                    if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                        j += 2
                        continue
                    break
                j += 1
            else:
                raise SiteError(_UNREADABLE)
            out += data[end:j]
            i = j
            continue
        if 0xE1 <= marker <= 0xEF or marker == 0xFE:
            i = end
            continue
        out += data[i:end]
        i = end


_PNG_DROP = {b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME"}


def _strip_png(data: bytes) -> bytes:
    out = bytearray(data[:8])
    i = 8
    n = len(data)
    seen_end = False
    while i < n:
        if i + 12 > n:
            raise SiteError(_DAMAGED)
        (length,) = struct.unpack(">I", data[i : i + 4])
        end = i + 12 + length
        if end > n:
            raise SiteError(_DAMAGED)
        ctype = data[i + 4 : i + 8]
        if ctype not in _PNG_DROP:
            out += data[i:end]
        if ctype == b"IEND":
            seen_end = True
            break
        i = end
    if not seen_end:
        raise SiteError(_DAMAGED)
    return bytes(out)


def _strip_webp(data: bytes) -> bytes:
    n = len(data)
    chunks = bytearray()
    i = 12
    while i < n:
        if i + 8 > n:
            raise SiteError(_DAMAGED)
        fourcc = data[i : i + 4]
        (size,) = struct.unpack("<I", data[i + 4 : i + 8])
        end = i + 8 + size
        if end > n:
            raise SiteError(_DAMAGED)
        padded = end + (size & 1)
        if fourcc in (b"EXIF", b"XMP "):
            i = min(padded, n)
            continue
        chunk = bytearray(data[i : min(padded, n)])
        if fourcc == b"VP8X" and size >= 1:
            # Flags byte: EXIF is bit 3 (0x08), XMP is bit 2 (0x04).
            chunk[8] &= ~(0x08 | 0x04) & 0xFF
        chunks += chunk
        i = padded
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WEBP" + bytes(chunks)


def _skip_sub_blocks(data: bytes, i: int) -> int:
    n = len(data)
    while True:
        if i >= n:
            raise SiteError(_DAMAGED)
        size = data[i]
        i += 1
        if size == 0:
            return i
        i += size


def _strip_gif(data: bytes) -> bytes:
    n = len(data)
    if n < 13:
        raise SiteError(_DAMAGED)
    flags = data[10]
    i = 13
    if flags & 0x80:
        i += 3 * (2 << (flags & 0x07))
    if i > n:
        raise SiteError(_DAMAGED)
    out = bytearray(data[:i])
    while True:
        if i >= n:
            raise SiteError(_DAMAGED)
        block = data[i]
        if block == 0x3B:
            out.append(0x3B)
            return bytes(out)
        if block == 0x21:
            if i + 2 > n:
                raise SiteError(_DAMAGED)
            label = data[i + 1]
            end = _skip_sub_blocks(data, i + 2)
            keep = label == 0xF9  # graphic control (frame timing)
            if label == 0xFF and data[i + 2 : i + 14] == b"\x0bNETSCAPE2.0":
                keep = True
            if keep:
                out += data[i:end]
            i = end
        elif block == 0x2C:
            if i + 10 > n:
                raise SiteError(_DAMAGED)
            local = data[i + 9]
            j = i + 10
            if local & 0x80:
                j += 3 * (2 << (local & 0x07))
            j += 1  # LZW minimum code size
            end = _skip_sub_blocks(data, j)
            out += data[i:end]
            i = end
        else:
            raise SiteError(_DAMAGED)


def strip_metadata(kind: str, data: bytes) -> bytes:
    """Return the photo without EXIF, XMP, comments or other metadata."""
    if kind == "jpeg":
        return _strip_jpeg(data)
    if kind == "png":
        return _strip_png(data)
    if kind == "gif":
        return _strip_gif(data)
    if kind == "webp":
        return _strip_webp(data)
    raise SiteError(_BAD_PHOTO)


# ------------------------------------------------------------------ photos


def _stored_name(filename: str) -> tuple[str, str]:
    """Return (stem, extension) in the allowed characters."""
    base = re.split(r"[\\/]", str(filename))[-1].lower()
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    stem = re.sub(r"[^a-z0-9_-]", "-", stem)
    stem = re.sub(r"-{2,}", "-", stem).strip(".") or "photo"
    return stem[:80], ext


def _check_photo(filename: str, data: bytes) -> tuple[str, str]:
    """Return (kind, extension) or raise SiteError."""
    kind = _sniff(data)
    if kind == "heic":
        raise SiteError(HEIC_MESSAGE)
    ext = "." + _stored_name(filename)[1]
    if kind is None or _EXT_KIND.get(ext) != kind:
        raise SiteError(_BAD_PHOTO)
    return kind, ext


def save_photo(person_id: str, filename: str, data: bytes) -> str:
    """Store a photo in the person's uploads folder. Return the stored name."""
    if len(data) > MAX_PHOTO_BYTES:
        raise SiteError("That photo is larger than 10 MB.")
    kind, ext = _check_photo(filename, data)
    clean = strip_metadata(kind, data)
    with sites._lock:
        if sites.usage_bytes(person_id) + len(clean) > sites.storage_limit(person_id):
            raise SiteError(sites.limit_message(person_id))
        stem = _stored_name(filename)[0]
        n = 1
        while True:
            name = f"{stem}{'' if n == 1 else f'-{n}'}{ext}"
            path = sites.safe_path(person_id, "uploads", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                # Exclusive create that never follows a link.
                fd = os.open(
                    path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o644,
                )
            except FileExistsError:
                n += 1
                continue
            with os.fdopen(fd, "wb") as fh:
                fh.write(clean)
            return name


def delete_photo(person_id: str, name: str) -> None:
    """Delete one photo from the person's uploads folder.

    Only a regular file directly in the uploads folder is deleted, never a
    link or a folder. A copy the draft or a version still uses stays there.
    """
    with sites._lock:
        path = sites.safe_path(person_id, "uploads", name)
        folder = sites.safe_path(person_id, "uploads", "x").parent
        try:
            mode = os.lstat(path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            mode = None
        if path.parent != folder or mode is None or not stat.S_ISREG(mode):
            raise SiteError("That photo was not found.")
        os.unlink(path)


def list_uploads(person_id: str, sizes: bool = True) -> list[dict]:
    """Photos in the person's uploads folder, by name.

    Without sizes the photos are not read, and width and height are None.
    """
    folder = sites.safe_path(person_id, "uploads", "x").parent
    result: list[dict] = []
    try:
        entries = sorted(os.listdir(folder))
    except FileNotFoundError:
        return result
    for name in entries:
        path = folder / name
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        size = None
        if sizes:
            try:
                data = path.read_bytes()
            except OSError:
                continue
            size = image_size(data)
        result.append(
            {
                "name": name,
                "bytes": st.st_size,
                "width": size[0] if size else None,
                "height": size[1] if size else None,
            }
        )
    return result


# --------------------------------------------------------------------- zip


def _is_link_or_special(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    if not mode:
        return False
    fmt = stat.S_IFMT(mode)
    return fmt not in (0, stat.S_IFREG, stat.S_IFDIR)


def _read_counted(zf: zipfile.ZipFile, info: zipfile.ZipInfo, total: int) -> tuple[bytes, int]:
    """Read one entry in chunks, counting the bytes really unpacked."""
    buf = bytearray()
    with zf.open(info) as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ZIP_BYTES:
                raise SiteError("That zip unpacks to more than 50 MB.")
            buf += chunk
    return bytes(buf), total


def import_zip(person_id: str, data: bytes) -> list[str]:
    """Replace the draft with the files in a zip. Return the skipped names."""
    if len(data) > MAX_ZIP_BYTES:
        raise SiteError("That zip is larger than 50 MB.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SiteError("That file is not a zip file.") from None
    except (ValueError, OSError):
        raise SiteError("This zip file could not be read.") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise SiteError("That zip has more than 500 files.")
        person = sites._person_dir(person_id)
        draft = sites.safe_path(person_id, "draft", "x").parent
        suffix = secrets.token_hex(6)
        new = person / f"draft.new-{suffix}"
        old = person / f"draft.old-{suffix}"
        skipped: list[str] = []
        total = 0
        written = 0
        with sites._lock:
            # Folders left by an import that stopped halfway.
            for pattern in ("draft.new-*", "draft.old-*"):
                for leftover in person.glob(pattern):
                    shutil.rmtree(leftover, ignore_errors=True)
            new.mkdir(parents=True)
            try:
                for info in infos:
                    name = info.filename
                    if info.is_dir() or name.endswith("/"):
                        continue
                    if _is_link_or_special(info):
                        skipped.append(name)
                        continue
                    try:
                        sites.safe_path(person_id, "draft", name)
                    except SiteError:
                        skipped.append(name)
                        continue
                    ext = os.path.splitext(name)[1]
                    if ext not in SERVED_TYPES:
                        skipped.append(name)
                        continue
                    try:
                        content, total = _read_counted(zf, info, total)
                    except (
                        zipfile.BadZipFile, zlib.error, lzma.LZMAError, OSError,
                        EOFError, NotImplementedError, RuntimeError,
                    ):
                        skipped.append(name)
                        continue
                    kind = _EXT_KIND.get(ext)
                    if kind is not None:
                        try:
                            if _sniff(content) != kind:
                                raise SiteError(_BAD_PHOTO)
                            content = strip_metadata(kind, content)
                        except SiteError:
                            skipped.append(name)
                            continue
                    target = new / name
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        fd = os.open(
                            target,
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                            0o644,
                        )
                    except OSError:
                        # A repeated name, or a file where a folder is needed.
                        skipped.append(name)
                        continue
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(content)
                    written += 1
                if not written:
                    raise SiteError("That zip has no files this site can show.")
                # The old draft is replaced, so it does not count, except the
                # files it shares with versions. The new one is already inside
                # the person's folder.
                after = sites.usage_bytes(person_id, exclude=(draft,))
                if after > sites.storage_limit(person_id):
                    raise SiteError(sites.limit_message(person_id))
                had_draft = draft.exists() or draft.is_symlink()
                if had_draft:
                    os.rename(draft, old)
                try:
                    os.rename(new, draft)
                except OSError:
                    if had_draft:
                        os.rename(old, draft)
                    raise
            except BaseException:
                shutil.rmtree(new, ignore_errors=True)
                raise
            if had_draft:
                shutil.rmtree(old, ignore_errors=True)
    return skipped
