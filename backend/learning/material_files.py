import logging
import re
import uuid
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.utils.cache import patch_cache_control
from PIL import Image


class PrivateStorage(FileSystemStorage):
    @property
    def location(self):
        return str(Path(settings.PRIVATE_ROOT).resolve())

    def url(self, name):
        raise ValueError("Chỉ mở tệp qua yêu cầu có xác thực.")


def private_name(instance, filename):
    return uuid.uuid4().hex + Path(filename).suffix.lower()


MIB = 1024 * 1024
LIMITS = {
    ".pdf": (10, "application/pdf"),
    ".docx": (10, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".pptx": (15, "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".mp4": (30, "video/mp4"),
    ".jpg": (2, "image/jpeg"),
    ".jpeg": (2, "image/jpeg"),
    ".png": (2, "image/png"),
}


def office_valid(file, ext):
    doc = ext == ".docx"
    main = "word/document.xml" if doc else "ppt/presentation.xml"
    kind = "wordprocessingml.document" if doc else "presentationml.presentation"
    content = "application/vnd.openxmlformats-officedocument." + kind + ".main+xml"
    with ZipFile(file) as archive:
        items = archive.infolist()
        if len(items) > 2000 or sum(i.file_size for i in items) > 64 * MIB:
            return False
        names = set()
        for item in items:
            name = item.filename.lower()
            if (name in names or name.startswith("/") or "\\" in name or ".." in name.split("/")
                    or ":" in name or "vba" in name or "activex/" in name or "embeddings/" in name
                    or name.endswith((".exe", ".dll"))
                    or name.endswith(".bin") and not re.fullmatch(r"(word|ppt)/printersettings/printersettings[0-9]+\.bin", name)
                    or item.flag_bits & 1 or item.compress_type not in (0, 8)):
                return False
            names.add(name)
        if archive.testzip() or archive.getinfo(main).file_size > 8 * MIB:
            return False
        if archive.getinfo("_rels/.rels").file_size > MIB:
            return False
        relationships = ElementTree.fromstring(archive.read("_rels/.rels"))
        if not any(node.get("Type", "").endswith("/officeDocument") and
                   node.get("Target", "").lstrip("/") == main and node.get("TargetMode") != "External"
                   for node in relationships):
            return False
        if archive.getinfo("[Content_Types].xml").file_size > MIB:
            return False
        types = archive.read("[Content_Types].xml")
        if b"macroenabled" in types.lower() or b"vbaproject" in types.lower():
            return False
        root = ElementTree.fromstring(archive.read(main))
        tag = "wordprocessingml/2006/main}document" if doc else "presentationml/2006/main}presentation"
        return root.tag == "{http://schemas.openxmlformats.org/" + tag and any(
            node.get("PartName") == "/" + main and node.get("ContentType") == content
            for node in ElementTree.fromstring(types))


def mp4_valid(file):
    boxes = set()
    for _ in range(4096):
        start = file.tell()
        if start == file.size:
            return {b"ftyp", b"moov", b"mdat"} <= boxes
        size = int.from_bytes(file.read(4), "big")
        box = file.read(4)
        if size == 1:
            size = int.from_bytes(file.read(8), "big")
        elif size == 0:
            size = file.size - start
        end = start + size
        if end > file.size or end <= file.tell():
            return False
        if not boxes and (box != b"ftyp" or size < 16 or file.read(4) not in
                          (b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ")):
            return False
        if box == b"moov" and (size < 16 or file.read(8)[4:] != b"mvhd"):
            return False
        boxes.add(box)
        file.seek(end)
    return False


def validate_upload(file, cover=False):
    name = file.name or ""
    ext = Path(name).suffix.lower()
    if not name.strip() or len(name) > 200 or any(ord(c) < 32 or c in "/\\" for c in name):
        raise ValidationError("Tên tệp không hợp lệ hoặc quá 200 ký tự.")
    if ext not in LIMITS or cover != (ext in (".jpg", ".jpeg", ".png")):
        raise ValidationError("Định dạng tệp không được hỗ trợ.")
    limit, mime = LIMITS[ext]
    if not 0 < file.size <= limit * MIB or file.content_type != mime:
        raise ValidationError(f"Sai loại tệp, tệp trống hoặc vượt {limit} MiB.")
    try:
        file.seek(0)
        if cover:
            with Image.open(file, formats=["PNG", "JPEG"]) as image:
                if image.width * image.height > 13_000_000 or Image.MIME[image.format] != mime:
                    raise ValidationError("Sai định dạng ảnh hoặc vượt 13 triệu điểm ảnh.")
                image.load()
            valid = True
        elif ext == ".pdf":
            valid = file.read(8).startswith((b"%PDF-1.", b"%PDF-2."))
            file.seek(max(0, file.size - 1024))
            tail = file.read(1024).rstrip()
            valid = valid and b"startxref" in tail and tail.endswith(b"%%EOF")
        elif ext == ".mp4":
            valid = mp4_valid(file)
        else:
            valid = office_valid(file, ext)
        file.seek(0)
    except (OSError, ValueError, KeyError, SyntaxError, BadZipFile, CompressionError,
            Image.DecompressionBombError, EOFError, NotImplementedError):
        valid = False
    if not valid:
        raise ValidationError("Không đọc được tệp hoặc nội dung không đúng định dạng.")


def cleanup(files):
    from .models import Material, OnlineClass

    for field, name in files:
        try:
            if (not Material.objects.filter(file=name).exists() and not Material.objects.filter(cover=name).exists()
                    and not OnlineClass.objects.filter(cover=name).exists()):
                field.storage.delete(name)
        except Exception:
            logging.getLogger(__name__).warning("Cần đối soát tệp học liệu chưa dọn.")



def chunks(file, start, length):
    with file.open("rb") as stream:
        stream.seek(start)
        while length:
            block = stream.read(min(length, 65536))
            if not block:
                break
            yield block
            length -= len(block)


def private_response(file, header):
    ext = Path(file.name).suffix.lower()
    if ext != ".mp4" or not header:
        response = FileResponse(file.open("rb"), as_attachment=ext != ".mp4", filename="hoc-lieu" + ext)
    else:
        size = file.size
        match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", header)
        first, last = match.groups() if match else ("", "")
        start = int(first) if first else max(0, size - int(last or 0))
        end = min(int(last), size - 1) if first and last else size - 1
        if start > end:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
        else:
            length = end - start + 1
            response = StreamingHttpResponse(chunks(file, start, length), status=206, content_type="video/mp4")
            response["Content-Range"] = f"bytes {start}-{end}/{size}"
            response["Content-Length"] = length
    if ext == ".mp4":
        response["Accept-Ranges"] = "bytes"
    patch_cache_control(response, private=True, no_store=True)
    return response
