import contextlib
import importlib.util
import io
import os
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_PATH = REPO_ROOT / "main.py"
ASSET_PATH = REPO_ROOT / "assets" / "entry.png"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SCRATCH_ROOT = REPO_ROOT / ".test_scratch"


def load_main():
    spec = importlib.util.spec_from_file_location("entry_main", MAIN_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_minimal_png_bytes(width: int, height: int, total_size: int | None = None) -> bytes:
    """Build a buffer with a valid PNG signature and IHDR for validator tests."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # chunk: length(4) + type(4) + data(13) + crc(4)
    import zlib

    crc = struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF)
    data = PNG_SIGNATURE + struct.pack(">I", 13) + b"IHDR" + ihdr_data + crc
    if total_size is not None:
        if total_size < len(data):
            raise ValueError("total_size too small")
        data += b"\x00" * (total_size - len(data))
    return data


class EntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        SCRATCH_ROOT.mkdir(exist_ok=True)
        cls.main = load_main()
        cls.asset_bytes = ASSET_PATH.read_bytes()

    @classmethod
    def tearDownClass(cls):
        # remove only if empty or contains only leftovers we may have missed; be safe.
        if SCRATCH_ROOT.exists():
            for child in sorted(SCRATCH_ROOT.rglob("*"), reverse=True):
                if child.is_file() or child.is_symlink():
                    child.unlink()
                elif child.is_dir():
                    child.rmdir()
            SCRATCH_ROOT.rmdir()

    def make_scratch(self) -> Path:
        return Path(tempfile.mkdtemp(dir=SCRATCH_ROOT))

    def cleanup_scratch(self, path: Path) -> None:
        if not path.exists():
            return
        for child in sorted(path.rglob("*"), reverse=True):
            if child.is_file() or child.is_symlink():
                child.unlink()
            elif child.is_dir():
                child.rmdir()
        path.rmdir()

    def test_real_asset_is_valid_png_1024_square_under_1mib(self):
        data = self.asset_bytes
        self.assertTrue(data.startswith(PNG_SIGNATURE))
        self.assertEqual(len(data), 284050)
        self.assertLessEqual(len(data), 1024 * 1024)
        self.assertEqual(struct.unpack(">I", data[8:12])[0], 13)
        self.assertEqual(data[12:16], b"IHDR")
        self.assertEqual(struct.unpack(">II", data[16:24]), (1024, 1024))
        # validator should accept it
        self.main.validate_png(data)

    def test_validate_png_rejects_bad_signature(self):
        bad = b"NOTPNG" + self.asset_bytes[6:]
        with self.assertRaises(ValueError):
            self.main.validate_png(bad)

    def test_validate_png_rejects_truncated_before_ihdr(self):
        with self.assertRaises(ValueError):
            self.main.validate_png(PNG_SIGNATURE + b"short")

    def test_validate_png_rejects_invalid_ihdr_type(self):
        bad = bytearray(self.asset_bytes)
        bad[12:16] = b"NOPE"
        with self.assertRaises(ValueError):
            self.main.validate_png(bytes(bad))

    def test_validate_png_rejects_invalid_ihdr_length(self):
        bad = bytearray(self.asset_bytes)
        bad[8:12] = struct.pack(">I", 12)
        with self.assertRaises(ValueError):
            self.main.validate_png(bytes(bad))

    def test_validate_png_rejects_wrong_dimensions(self):
        bad = make_minimal_png_bytes(1023, 1024)
        with self.assertRaises(ValueError):
            self.main.validate_png(bad)
        bad2 = make_minimal_png_bytes(1024, 1023)
        with self.assertRaises(ValueError):
            self.main.validate_png(bad2)

    def test_validate_png_rejects_oversize(self):
        data = self.asset_bytes + (b"\x00" * ((1024 * 1024 - len(self.asset_bytes)) + 1))
        self.assertGreater(len(data), 1024 * 1024)
        with self.assertRaises(ValueError):
            self.main.validate_png(data)

    def test_validate_png_accepts_exact_1mib_boundary(self):
        # Size rule is <= 1 MiB; a buffer at exactly the boundary should pass size.
        data = make_minimal_png_bytes(1024, 1024, total_size=1024 * 1024)
        self.assertEqual(len(data), 1024 * 1024)
        self.main.validate_png(data)

    def test_resolve_output_path_prefers_makefun_output_dir(self):
        env = {"MAKEFUN_OUTPUT_DIR": "/srv/out-a", "OUTPUT_DIR": "/srv/out-b"}
        self.assertEqual(self.main.resolve_output_path(env), Path("/srv/out-a/entry.png"))

    def test_resolve_output_path_uses_output_dir_fallback(self):
        env = {"OUTPUT_DIR": "/srv/out-b"}
        self.assertEqual(self.main.resolve_output_path(env), Path("/srv/out-b/entry.png"))

    def test_resolve_output_path_defaults_to_output(self):
        self.assertEqual(self.main.resolve_output_path({}), Path("/output/entry.png"))

    def test_resolve_output_path_appends_entry_png_to_directory_named_entry_png(self):
        # Env vars are directory paths; a directory literally named entry.png is valid.
        env = {"MAKEFUN_OUTPUT_DIR": "/srv/entry.png"}
        self.assertEqual(
            self.main.resolve_output_path(env),
            Path("/srv/entry.png/entry.png"),
        )
        env2 = {"OUTPUT_DIR": "/srv/entry.png"}
        self.assertEqual(
            self.main.resolve_output_path(env2),
            Path("/srv/entry.png/entry.png"),
        )

    def test_resolve_output_path_empty_makefun_falls_back_to_output_dir(self):
        env = {"MAKEFUN_OUTPUT_DIR": "", "OUTPUT_DIR": "/srv/out-b"}
        self.assertEqual(self.main.resolve_output_path(env), Path("/srv/out-b/entry.png"))

    def test_resolve_output_path_empty_output_dir_falls_back_to_output(self):
        env = {"OUTPUT_DIR": ""}
        self.assertEqual(self.main.resolve_output_path(env), Path("/output/entry.png"))

    def test_resolve_output_path_empty_makefun_and_empty_output_dir_falls_back_to_output(self):
        env = {"MAKEFUN_OUTPUT_DIR": "", "OUTPUT_DIR": ""}
        self.assertEqual(self.main.resolve_output_path(env), Path("/output/entry.png"))

    def test_main_writes_exact_bytes_to_makefun_output_dir(self):
        scratch = self.make_scratch()
        try:
            out = scratch / "makefun"
            env = {"MAKEFUN_OUTPUT_DIR": str(out), "OUTPUT_DIR": str(scratch / "other")}
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    self.main.main()
            result = out / "entry.png"
            self.assertTrue(result.exists())
            self.assertEqual(result.read_bytes(), self.asset_bytes)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "")
        finally:
            self.cleanup_scratch(scratch)

    def test_main_writes_exact_bytes_to_output_dir_fallback(self):
        scratch = self.make_scratch()
        try:
            out = scratch / "fallback"
            env = {"OUTPUT_DIR": str(out)}
            with mock.patch.dict(os.environ, env, clear=True):
                self.main.main()
            result = out / "entry.png"
            self.assertEqual(result.read_bytes(), self.asset_bytes)
        finally:
            self.cleanup_scratch(scratch)

    def test_main_writes_into_directory_literally_named_entry_png(self):
        scratch = self.make_scratch()
        try:
            # A directory whose name is entry.png is still a directory path.
            dir_named_entry = scratch / "entry.png"
            dir_named_entry.mkdir()
            env = {"MAKEFUN_OUTPUT_DIR": str(dir_named_entry)}
            with mock.patch.dict(os.environ, env, clear=True):
                self.main.main()
            result = dir_named_entry / "entry.png"
            self.assertTrue(result.is_file())
            self.assertEqual(result.read_bytes(), self.asset_bytes)
        finally:
            self.cleanup_scratch(scratch)

    def test_main_empty_makefun_output_dir_falls_back_to_output_dir(self):
        scratch = self.make_scratch()
        try:
            out = scratch / "fallback"
            env = {"MAKEFUN_OUTPUT_DIR": "", "OUTPUT_DIR": str(out)}
            with mock.patch.dict(os.environ, env, clear=True):
                self.main.main()
            result = out / "entry.png"
            self.assertEqual(result.read_bytes(), self.asset_bytes)
        finally:
            self.cleanup_scratch(scratch)

    def test_main_default_path_resolution_targets_output_entry(self):
        # Do not write to /output; verify resolution and that main uses it.
        scratch = self.make_scratch()
        try:
            called = {}

            def fake_atomic_write(path, data, mode=0o644):
                called["path"] = path
                called["data"] = data
                called["mode"] = mode
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(self.main, "atomic_write", side_effect=fake_atomic_write):
                    self.main.main()
            self.assertEqual(called["path"], Path("/output/entry.png"))
            self.assertEqual(called["data"], self.asset_bytes)
            self.assertEqual(called["mode"], 0o644)
        finally:
            self.cleanup_scratch(scratch)

    def test_atomic_write_creates_parent_dirs_and_sets_mode_0644(self):
        scratch = self.make_scratch()
        try:
            target = scratch / "nested" / "deep" / "entry.png"
            self.main.atomic_write(target, self.asset_bytes, mode=0o644)
            self.assertTrue(target.exists())
            self.assertEqual(target.read_bytes(), self.asset_bytes)
            mode = stat.S_IMODE(target.stat().st_mode)
            self.assertEqual(mode, 0o644)
        finally:
            self.cleanup_scratch(scratch)

    def test_atomic_write_leaves_no_temp_files_on_success(self):
        scratch = self.make_scratch()
        try:
            target = scratch / "entry.png"
            self.main.atomic_write(target, self.asset_bytes, mode=0o644)
            leftovers = list(scratch.iterdir())
            self.assertEqual(leftovers, [target])
        finally:
            self.cleanup_scratch(scratch)

    def test_atomic_write_cleans_up_temp_file_on_replace_failure(self):
        scratch = self.make_scratch()
        try:
            target = scratch / "entry.png"
            target.write_bytes(b"original")

            def boom(src, dst):
                raise OSError("simulated replace failure")

            with mock.patch("os.replace", side_effect=boom):
                with self.assertRaises(OSError):
                    self.main.atomic_write(target, b"new-data", mode=0o644)

            self.assertEqual(target.read_bytes(), b"original")
            leftovers = [p for p in scratch.iterdir() if p.name != "entry.png"]
            self.assertEqual(leftovers, [])
        finally:
            self.cleanup_scratch(scratch)

    def test_atomic_write_cleans_up_temp_file_on_write_failure(self):
        scratch = self.make_scratch()
        try:
            target = scratch / "entry.png"

            real_fdopen = os.fdopen

            def bad_fdopen(fd, mode):
                handle = real_fdopen(fd, mode)

                def failing_write(_data):
                    raise OSError("simulated write failure")

                handle.write = failing_write  # type: ignore[assignment]
                return handle

            with mock.patch("os.fdopen", side_effect=bad_fdopen):
                with self.assertRaises(OSError):
                    self.main.atomic_write(target, self.asset_bytes, mode=0o644)

            leftovers = list(scratch.iterdir())
            self.assertEqual(leftovers, [])
        finally:
            self.cleanup_scratch(scratch)

    def test_repeated_runs_are_deterministic(self):
        scratch = self.make_scratch()
        try:
            out = scratch / "out"
            env = {"MAKEFUN_OUTPUT_DIR": str(out)}
            with mock.patch.dict(os.environ, env, clear=True):
                self.main.main()
                first = (out / "entry.png").read_bytes()
                self.main.main()
                second = (out / "entry.png").read_bytes()
            self.assertEqual(first, self.asset_bytes)
            self.assertEqual(second, self.asset_bytes)
        finally:
            self.cleanup_scratch(scratch)

    def test_main_fails_on_missing_asset(self):
        scratch = self.make_scratch()
        try:
            out = scratch / "out"
            env = {"MAKEFUN_OUTPUT_DIR": str(out)}
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(self.main, "asset_path", return_value=scratch / "missing.png"):
                    with self.assertRaises(FileNotFoundError):
                        self.main.main()
            self.assertFalse((out / "entry.png").exists())
        finally:
            self.cleanup_scratch(scratch)

    def test_main_fails_on_invalid_asset_and_writes_nothing(self):
        scratch = self.make_scratch()
        try:
            bad = scratch / "bad.png"
            bad.write_bytes(b"not a png")
            out = scratch / "out"
            env = {"MAKEFUN_OUTPUT_DIR": str(out)}
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(self.main, "asset_path", return_value=bad):
                    with self.assertRaises(ValueError):
                        self.main.main()
            self.assertFalse((out / "entry.png").exists())
        finally:
            self.cleanup_scratch(scratch)

    def test_read_asset_bytes_returns_exact_bytes(self):
        data = self.main.read_asset_bytes()
        self.assertEqual(data, self.asset_bytes)


if __name__ == "__main__":
    unittest.main()
