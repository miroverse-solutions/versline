"""Bindings for TinyASR C API v10. No model or native library ships with Versline."""

from __future__ import annotations

import ctypes as c
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from versline.services.transcript_cache import cache_dir


def identity(path: Path) -> str:
    if not path.is_file():
        raise RuntimeError(
            f"Missing TinyASR file: {path}. Check --tinyasr-home and build with cargo build --release --features c-api."
        )
    stat = path.stat()
    return f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"


def _cached(source: Path, name: str, build) -> Path:
    key = hashlib.sha256(identity(source).encode()).hexdigest()[:20]
    root = cache_dir().parent / "tinyasr" / key
    target = root / name
    if not target.exists():
        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=root) as tmp:
            temporary = Path(tmp) / name
            build(temporary)
            temporary.replace(target)
    return target


def unpack(source: Path) -> Path:
    if source.suffix != ".gz":
        return source

    def extract(target):
        with gzip.open(source, "rb") as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst)

    try:
        return _cached(source, source.stem, extract)
    except (OSError, EOFError) as exc:
        raise RuntimeError(f"Cannot extract TinyASR model {source}: {exc}") from exc


def _link(archive: Path) -> Path:
    # ctypes needs a shared library. The upstream static archive already contains PIC.
    def build(target):
        if sys.platform == "darwin":
            args = ["-dynamiclib", "-Wl,-all_load", str(archive)]
        else:
            args = [
                "-shared",
                "-Wl,--whole-archive",
                str(archive),
                "-Wl,--no-whole-archive",
                "-ldl",
                "-lm",
                "-lpthread",
            ]
        try:
            subprocess.run(["cc", *args, "-o", str(target)], check=True, capture_output=True, text=True)
        except FileNotFoundError as exc:
            raise RuntimeError("Install a C compiler (cc) to link libtinyasr.a on first use.") from exc
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"Cannot link {archive}: {exc.stderr[-1000:]}") from exc

    return _cached(archive, "libtinyasr.dylib" if sys.platform == "darwin" else "libtinyasr.so", build)


def _bind(archive: Path):
    try:
        lib = c.CDLL(str(_link(archive)))
    except OSError as exc:
        raise RuntimeError(f"Cannot load {archive}. Rebuild with --features c-api: {exc}") from exc
    ptr, string, size, uint = c.c_void_p, c.c_char_p, c.c_size_t, c.c_uint32

    def bind(name, result, *args):
        try:
            fn = getattr(lib, name)
        except AttributeError as exc:
            raise RuntimeError(f"Missing {name}. Rebuild TinyASR with --features c-api.") from exc
        fn.restype, fn.argtypes = result, args

    bind("tinyasr_version", uint)
    if lib.tinyasr_version() != 10:
        raise RuntimeError("This version of Versline needs TinyASR C API version 10.")
    bind("tinyasr_load_file", ptr, string, string, string, size)
    bind("tinyasr_set_threads", None, ptr, uint)
    bind("tinyasr_free", None, ptr)
    bind("tinyasr_file_new", ptr, ptr, string, uint, string, size)
    bind("tinyasr_file_push", None, ptr, ptr, size)
    bind("tinyasr_file_next", string, ptr)
    bind("tinyasr_file_finish", None, ptr)
    bind("tinyasr_file_free", None, ptr)
    bind("tinylid_load", ptr, ptr, size)
    bind("tinylid_set_vad", c.c_int, ptr, ptr, size)
    bind("tinylid_set_threads", None, ptr, uint)
    bind("tinylid_detect", c.c_int, ptr, ptr, size, string, string, size, c.POINTER(c.c_float))
    bind("tinylid_free", None, ptr)
    return lib


class Recognizer:
    """Own the native resources for a recording. Reuse models across language changes."""

    def __init__(self, archive, vad, packs, lid, threads, beam):
        self.lib = _bind(archive)
        self.vad = unpack(vad)
        self.beam = beam
        self.models = {}
        self.lid = None
        self.file = None
        self.candidates = ",".join(packs).encode()
        self.err = c.create_string_buffer(1024)
        try:
            for lang, pack in packs.items():
                model = self.lib.tinyasr_load_file(
                    os.fsencode(unpack(pack)), os.fsencode(self.vad), self.err, len(self.err)
                )
                if not model:
                    raise RuntimeError(f"TinyASR {pack}: {self.err.value.decode(errors='replace')}")
                self.models[lang] = model
                self.lib.tinyasr_set_threads(model, threads)
                # Validate even languages that may never occur in this recording.
                self.start(lang)
                self.close_file()
            if lid:
                data = unpack(lid).read_bytes()
                self.lid = self.lib.tinylid_load(data, len(data))
                vad_data = self.vad.read_bytes()
                if not self.lid or self.lib.tinylid_set_vad(self.lid, vad_data, len(vad_data)):
                    raise RuntimeError(f"Cannot load TinyLID or Silero VAD from {lid.parent}")
                self.lib.tinylid_set_threads(self.lid, threads)
        except BaseException:
            self.close()
            raise

    def detect(self, pcm: bytes) -> tuple[str | None, float]:
        lang = c.create_string_buffer(32)
        confidence = c.c_float()
        result = self.lib.tinylid_detect(
            self.lid, pcm, len(pcm) // 4, self.candidates, lang, len(lang), c.byref(confidence)
        )
        if result < 0:
            raise RuntimeError("TinyLID language detection failed")
        return (lang.value.decode().lower() if result else None), confidence.value

    def start(self, lang):
        self.file = self.lib.tinyasr_file_new(
            self.models[lang], lang.encode(), self.beam, self.err, len(self.err)
        )
        if not self.file:
            raise RuntimeError(f"TinyASR language {lang}: {self.err.value.decode(errors='replace')}")

    def feed(self, pcm: bytes | None):
        if pcm is None:
            self.lib.tinyasr_file_finish(self.file)
        else:
            self.lib.tinyasr_file_push(self.file, pcm, len(pcm) // 4)
        while raw := self.lib.tinyasr_file_next(self.file):
            yield from json.loads(raw)
        if pcm is None:
            self.close_file()

    def close_file(self):
        if self.file:
            self.lib.tinyasr_file_free(self.file)
            self.file = None

    def close(self):
        self.close_file()
        if self.lid:
            self.lib.tinylid_free(self.lid)
            self.lid = None
        for model in self.models.values():
            self.lib.tinyasr_free(model)
        self.models.clear()
