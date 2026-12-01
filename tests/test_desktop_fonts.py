import importlib.util
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "root/lsiopy/lib/python3.12/site-packages/selkies/desktop_fonts.py"
spec = importlib.util.spec_from_file_location("desktop_fonts", SOURCE)
fonts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fonts)


class DesktopFontSettingsTests(unittest.TestCase):
    def test_startup_preserves_dpi_theme_cursor_and_custom_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop_home = Path(directory)
            resources = desktop_home / ".Xresources"
            settings = desktop_home / ".xsettingsd"
            resources.write_text("! personal settings\nXft.dpi: 144\nXcursor.theme: breeze\nXTerm*faceName: monospace\nXft.hintstyle: hintfull\n")
            settings.write_text('# theme\nNet/ThemeName "Adwaita-dark"\nXft/DPI 147456\nXft/RGBA "rgb"\n')
            fonts.prepare_font_settings(desktop_home)
            self.assertIn("Xft.dpi: 144\n", resources.read_text())
            self.assertIn("Xcursor.theme: breeze\nXTerm*faceName: monospace\n", resources.read_text())
            self.assertIn('Net/ThemeName "Adwaita-dark"\nXft/DPI 147456\n', settings.read_text())
            self.assertIn("Xft.hintstyle: hintslight\n", resources.read_text())
            self.assertIn('Xft/RGBA "none"\n', settings.read_text())

    def test_reconnect_updates_dpi_without_reverting_font_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop_home = Path(directory)
            resources = desktop_home / ".Xresources"
            settings = desktop_home / ".xsettingsd"
            resources.write_text("Xft.dpi: 96\nXft.dpi: 120\nXft.hintstyle: hintfull\nXft.hintstyle: hintmedium\n")
            settings.write_text('Xft/DPI 98304\nXft/HintStyle "hintfull"\n')
            for dpi in (120, 192, 96):
                fonts.prepare_font_settings(desktop_home, dpi)
                self.assertEqual(resources.read_text().count("Xft.dpi:"), 1)
                self.assertEqual(resources.read_text().count("Xft.hintstyle:"), 1)
                self.assertIn(f"Xft.dpi: {dpi}\n", resources.read_text())
                self.assertIn(f"Xft/DPI {dpi * 1024}\n", settings.read_text())
                self.assertIn('Xft/HintStyle "hintslight"\n', settings.read_text())

    def test_repeat_is_idempotent_and_preserves_symlink_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            desktop_home = Path(directory)
            target = desktop_home / "custom-settings"
            target.write_text('Net/IconThemeName "Papirus"\n')
            target.chmod(0o600)
            settings = desktop_home / ".xsettingsd"
            settings.symlink_to(target.name)
            fonts.prepare_font_settings(desktop_home)
            initial = target.read_bytes()
            timestamp = target.stat().st_mtime_ns
            fonts.prepare_font_settings(desktop_home)
            self.assertTrue(settings.is_symlink())
            self.assertEqual(target.read_bytes(), initial)
            self.assertEqual(target.stat().st_mtime_ns, timestamp)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_invalid_dpi_does_not_modify_existing_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            resources = Path(directory) / ".Xresources"
            resources.write_text("Xft.dpi: 144\n")
            for dpi in (-1, 0, True, 1.5, "192"):
                with self.assertRaises(ValueError):
                    fonts.prepare_font_settings(directory, dpi)
            self.assertEqual(resources.read_text(), "Xft.dpi: 144\n")

    def test_apply_merges_xresources_and_reloads_only_own_xsettingsd(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(fonts.shutil, "which", return_value="available"), patch.object(fonts.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, "", "")
                self.assertTrue(fonts.apply_font_settings(144, desktop_home=directory))
            self.assertEqual(run.call_args_list[0].args[0], ["xrdb", "-merge", str(Path(directory) / ".Xresources")])
            self.assertEqual(run.call_args_list[1].args[0], ["pkill", "-HUP", "-u", str(os.getuid()), "-x", "xsettingsd"])
            self.assertTrue(all(call.kwargs["timeout"] == 5 for call in run.call_args_list))

    def test_xrdb_failure_does_not_discard_settings_or_skip_daemon_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(fonts.shutil, "which", return_value="available"), patch.object(fonts.subprocess, "run") as run:
                run.side_effect = [subprocess.CompletedProcess([], 1, "", "display unavailable"), subprocess.CompletedProcess([], 1, "", "")]
                with self.assertLogs("desktop_fonts", level=logging.WARNING):
                    self.assertFalse(fonts.apply_font_settings(desktop_home=directory))
            self.assertEqual(run.call_count, 2)
            self.assertIn('Xft/RGBA "none"', (Path(directory) / ".xsettingsd").read_text())


@unittest.skipUnless(shutil.which("fc-match"), "fontconfig tools unavailable")
class FontconfigPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        config = Path(self.temporary.name) / "fonts.conf"
        policies = ROOT / "root/etc/fonts/conf.d"
        # Load package defaults, not the test host's personal font overrides.
        config.write_text(
            '<fontconfig><dir>/usr/share/fonts</dir>'
            f'<cachedir>{self.temporary.name}/cache</cachedir>'
            '<include ignore_missing="yes">/etc/fonts/conf.d/49-sansserif.conf</include>'
            f'<include>{policies / "49-selkies-font-families.conf"}</include>'
            '<include ignore_missing="yes">/etc/fonts/conf.d/60-latin.conf</include>'
            '<include ignore_missing="yes">/etc/fonts/conf.d/65-nonlatin.conf</include>'
            '<include ignore_missing="yes">/etc/fonts/conf.d/70-fonts-noto-cjk.conf</include>'
            f'<include>{policies / "99-selkies-font-rendering.conf"}</include>'
            '</fontconfig>'
        )
        self.environment = dict(os.environ, FONTCONFIG_FILE=str(config))
        for family in ("Noto Sans", "Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Color Emoji"):
            if self.match(family)[0] != family:
                self.skipTest(f"{family} not installed")

    def match(self, pattern):
        result = subprocess.run(
            ["fc-match", "-f", "%{family}|%{hintstyle}|%{rgba}|%{antialias}|%{embeddedbitmap}|%{color}", pattern],
            env=self.environment, capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stderr, "")
        return result.stdout.split("|")

    def test_latin_chinese_and_japanese_match_their_outline_families(self):
        for pattern, expected in (
            ("sans-serif:lang=en", "Noto Sans"),
            ("sans-serif:lang=zh-cn:charset=4e2d", "Noto Sans CJK SC"),
            ("sans-serif:lang=ja:charset=65e5", "Noto Sans CJK JP"),
            ("Microsoft YaHei:lang=zh-cn", "Noto Sans CJK SC"),
            ("PingFang SC:lang=zh-cn", "Noto Sans CJK SC"),
        ):
            with self.subTest(pattern=pattern):
                matched = self.match(pattern)
                self.assertEqual(matched[:5], [expected, "1", "5", "True", "False"])

    def test_color_emoji_bitmap_is_preserved(self):
        matched = self.match("Noto Color Emoji")
        self.assertEqual(matched[0], "Noto Color Emoji")
        self.assertNotEqual(matched[4], "False")
        self.assertEqual(matched[5], "True")


if __name__ == "__main__":
    unittest.main()
