import hashlib
import http.client
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("harmony_fonts", ROOT / "scripts/install_harmony_fonts.py")
fonts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fonts)


class HarmonyFontInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.archive = self.directory / "official.zip"
        self.destination = self.directory / "installed"
        self.original = {name: ("original " + name).encode() for name in fonts.ASSET_SHA256}
        self.asset_hashes = {name: hashlib.sha256(data).hexdigest() for name, data in self.original.items()}

    def make_archive(self, content=None, duplicate=None):
        with zipfile.ZipFile(self.archive, "w") as archive:
            for name, data in (self.original if content is None else content).items():
                archive.writestr(fonts.ARCHIVE_PREFIX + name, data)
            archive.writestr(fonts.ARCHIVE_PREFIX + "HarmonyOS_Sans_SC_Thin.ttf", b"unselected weight")
            archive.writestr("../escape.ttf", b"not selected or extracted")
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    archive.writestr(fonts.ARCHIVE_PREFIX + duplicate, self.original[duplicate])
        return hashlib.sha256(self.archive.read_bytes()).hexdigest()

    def install_fixture(self, archive_hash):
        with patch.object(fonts, "ARCHIVE_SHA256", archive_hash), patch.object(fonts, "ASSET_SHA256", self.asset_hashes):
            return fonts.install_fonts(self.archive, self.destination)

    def assert_existing_install_untouched(self):
        self.assertEqual(list(self.destination.iterdir()), [self.destination / "existing"])
        self.assertEqual((self.destination / "existing").read_bytes(), b"keep")

    def preserve_existing_install(self):
        self.destination.mkdir()
        (self.destination / "existing").write_bytes(b"keep")

    def test_installs_only_selected_original_bytes_and_license(self):
        checksum = self.make_archive()
        installed = self.install_fixture(checksum)
        self.assertEqual(len(installed), 4)
        for name, data in self.original.items():
            directory = fonts.LICENSE_DIRECTORY if name == "LICENSE.txt" else fonts.FONT_DIRECTORY
            target = self.destination / directory / name
            self.assertEqual(target.read_bytes(), data)
            self.assertEqual(target.stat().st_mode & 0o777, 0o644)
        self.assertEqual(len(list((self.destination / fonts.FONT_DIRECTORY).iterdir())), 3)
        self.assertFalse((self.directory / "escape.ttf").exists())
        self.install_fixture(checksum)
        self.assertEqual(len(list((self.destination / fonts.FONT_DIRECTORY).iterdir())), 3)

    def test_archive_hash_mismatch_does_not_create_install_paths(self):
        self.make_archive()
        with self.assertRaisesRegex(ValueError, "archive SHA256 mismatch"):
            fonts.install_fonts(self.archive, self.destination)
        self.assertFalse(self.destination.exists())

    def test_missing_license_or_changed_final_asset_preserves_existing_install(self):
        self.preserve_existing_install()
        for damaged in ("missing_license", "changed_bold"):
            with self.subTest(damaged=damaged):
                content = dict(self.original)
                if damaged == "missing_license":
                    del content["LICENSE.txt"]
                else:
                    content["HarmonyOS_Sans_SC_Bold.ttf"] = b"changed"
                checksum = self.make_archive(content)
                with self.assertRaises(ValueError):
                    self.install_fixture(checksum)
                self.assert_existing_install_untouched()

    def test_duplicate_selected_member_is_rejected_before_install(self):
        checksum = self.make_archive(duplicate="HarmonyOS_Sans_SC_Regular.ttf")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.install_fixture(checksum)
        self.assertFalse(self.destination.exists())

    def test_empty_and_corrupt_archives_are_rejected_without_partial_install(self):
        for data, expected in ((b"", "empty"), (b"not a ZIP", "valid ZIP")):
            with self.subTest(data=data):
                self.archive.write_bytes(data)
                checksum = hashlib.sha256(data).hexdigest()
                with self.assertRaisesRegex(ValueError, expected):
                    self.install_fixture(checksum)
                self.assertFalse(self.destination.exists())

    def test_local_archive_cli_never_downloads(self):
        checksum = self.make_archive()
        with patch.object(fonts, "ARCHIVE_SHA256", checksum), patch.object(fonts, "ASSET_SHA256", self.asset_hashes):
            with patch.object(fonts, "download_archive") as download, patch("sys.stdout", new_callable=io.StringIO):
                result = fonts.main(["--archive", str(self.archive), "--root", str(self.destination)])
        self.assertEqual(result, 0)
        download.assert_not_called()

    def test_download_retries_are_bounded_and_replace_partial_content(self):
        class InterruptedResponse(io.BytesIO):
            def __init__(self, error):
                super().__init__(b"partial")
                self.error = error

            def read1(self, size=-1):
                chunk = super().read1(size)
                if chunk:
                    return chunk
                raise self.error

        for error in (OSError("interrupted download"), http.client.IncompleteRead(b"truncated")):
            with self.subTest(error=type(error).__name__):
                with patch.object(fonts.urllib.request, "urlopen", side_effect=[InterruptedResponse(error), io.BytesIO(b"complete")]) as request:
                    with patch.object(fonts.time, "sleep") as sleep:
                        fonts.download_archive(self.archive)
                self.assertEqual(self.archive.read_bytes(), b"complete")
                self.assertEqual(request.call_count, 2)
                self.assertEqual(request.call_args.args[0].full_url, fonts.ARCHIVE_URL)
                self.assertEqual(request.call_args.kwargs["timeout"], 30)
                sleep.assert_called_once_with(1)

        for error in (OSError("offline"), http.client.IncompleteRead(b"truncated")):
            with self.subTest(error=type(error).__name__):
                with patch.object(fonts.urllib.request, "urlopen", side_effect=error) as request:
                    with patch.object(fonts.time, "sleep"):
                        with self.assertRaises(type(error)):
                            fonts.download_archive(self.archive)
                self.assertEqual(request.call_count, 3)

    def test_download_prefers_single_read_chunks(self):
        class SingleReadResponse(io.BytesIO):
            def read(self, size=-1):
                raise AssertionError("An HTTP read may wait for multiple socket receives")

        with patch.object(fonts.urllib.request, "urlopen", return_value=SingleReadResponse(b"complete")):
            fonts.download_archive(self.archive)
        self.assertEqual(self.archive.read_bytes(), b"complete")

    def test_download_checks_deadline_before_and_after_chunk_reads(self):
        for times, expected_reads in (([0, 181], 0), ([0, 1, 181], 1)):
            with self.subTest(expected_reads=expected_reads):
                response = io.BytesIO(b"late data")
                with patch.object(response, "read1", wraps=response.read1) as read_chunk:
                    with patch.object(fonts.urllib.request, "urlopen", return_value=response), patch.object(fonts, "DOWNLOAD_ATTEMPTS", 1):
                        with patch.object(fonts.time, "monotonic", side_effect=times):
                            with self.assertRaisesRegex(TimeoutError, "time limit"):
                                fonts.download_archive(self.archive)
                    self.assertEqual(read_chunk.call_count, expected_reads)
                self.assertEqual(self.archive.read_bytes(), b"")

    def test_download_rejects_empty_and_oversized_payloads(self):
        for data in (b"", b"123456"):
            with self.subTest(data=data), patch.object(fonts, "MAX_ARCHIVE_BYTES", 5):
                with patch.object(fonts.urllib.request, "urlopen", return_value=io.BytesIO(data)):
                    with self.assertRaises(ValueError):
                        fonts.download_archive(self.archive)


if __name__ == "__main__":
    unittest.main()
