import importlib.util
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET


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
    PACKAGE_CONFIGS = (
        "30-metric-aliases.conf", "35-lang-normalize.conf", "40-nonlatin.conf",
        "45-generic.conf", "45-latin.conf", "48-spacing.conf", "49-sansserif.conf",
        "49-selkies-font-families.conf", "60-generic.conf", "60-latin.conf",
        "65-nonlatin.conf", "70-fonts-noto-cjk.conf", "90-synthetic.conf",
        "99-selkies-font-rendering.conf",
    )

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = self.make_environment(with_harmony=False)
        self.harmony_environment = self.make_environment(with_harmony=True)
        for family in ("Noto Sans", "Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Color Emoji"):
            if self.match(family)[0] != family:
                self.skipTest(f"{family} not installed")

    def make_environment(self, with_harmony, with_misans=False):
        suffix = "misans" if with_misans else "harmony" if with_harmony else "fallback"
        config = Path(self.temporary.name) / f"{suffix}.conf"
        policies = ROOT / "root/etc/fonts/conf.d"
        # Preserve Fontconfig's real top-level normalization (including "sans"
        # and "Sans Serif"), then load package rules without personal overrides.
        source = Path("/etc/fonts/fonts.conf")
        if not source.exists():
            self.skipTest("system Fontconfig defaults unavailable")
        document = ET.parse(source).getroot()
        for child in list(document):
            if child.tag in ("dir", "cachedir", "include"):
                document.remove(child)
        ET.SubElement(document, "dir").text = "/usr/share/fonts"
        ET.SubElement(document, "dir").text = "/usr/local/share/fonts"
        ET.SubElement(document, "cachedir").text = f"{self.temporary.name}/cache"
        if with_harmony:
            font_directory = os.environ.get("SELKIES_TEST_FONT_DIR")
            if font_directory:
                font_directory = Path(font_directory).resolve()
                self.assertTrue(font_directory.is_dir(), f"font test directory missing: {font_directory}")
                ET.SubElement(document, "dir").text = str(font_directory)
        excluded = []
        if not with_harmony:
            excluded.append("HarmonyOS Sans SC")
        if not with_misans:
            excluded.append("MiSans")
        if excluded:
            reject = ET.SubElement(ET.SubElement(document, "selectfont"), "rejectfont")
            for name in excluded:
                family = ET.SubElement(ET.SubElement(reject, "pattern"), "patelt", {"name": "family"})
                ET.SubElement(family, "string").text = name
        for name in self.PACKAGE_CONFIGS:
            path = policies / name
            if not path.exists():
                path = Path("/etc/fonts/conf.d") / name
            ET.SubElement(document, "include", {"ignore_missing": "yes"}).text = str(path)
        ET.ElementTree(document).write(config, encoding="utf-8", xml_declaration=True)
        return dict(os.environ, FONTCONFIG_FILE=str(config))

    def match(self, pattern, environment=None):
        result = subprocess.run(
            ["fc-match", "-f", "%{family}|%{hintstyle}|%{rgba}|%{antialias}|%{embeddedbitmap}|%{color}|%{style}|%{weight}|%{file}", pattern],
            env=environment or self.environment, capture_output=True, text=True, check=True, timeout=10,
        )
        self.assertEqual(result.stderr, "")
        matched = result.stdout.split("|")
        matched[0] = matched[0].split(",")[0]
        return matched

    def require_harmony(self):
        if self.match("HarmonyOS Sans SC", self.harmony_environment)[0] != "HarmonyOS Sans SC":
            if os.environ.get("SELKIES_TEST_FONT_DIR"):
                self.fail("SELKIES_TEST_FONT_DIR does not provide HarmonyOS Sans SC")
            self.skipTest("HarmonyOS Sans SC not installed; set SELKIES_TEST_FONT_DIR to test bundled fonts")

    def test_without_harmony_latin_and_cjk_fallbacks_remain_available(self):
        for pattern, expected in (
            ("sans-serif:lang=en", "Noto Sans"),
            ("sans-serif:lang=zh-cn", "Noto Sans CJK SC"),
            ("sans-serif:lang=zh-cn:charset=4e2d", "Noto Sans CJK SC"),
            ("sans-serif:lang=zh-sg", "Noto Sans CJK SC"),
            ("sans-serif:lang=ja:charset=65e5", "Noto Sans CJK JP"),
            ("sans-serif:lang=zh-tw", "Noto Sans CJK TC"),
            ("sans-serif:lang=zh-hk", "Noto Sans CJK HK"),
            ("Microsoft YaHei:lang=zh-cn", "Noto Sans CJK SC"),
            ("Microsoft YaHei UI:lang=zh-cn", "Noto Sans CJK SC"),
            ("PingFang SC:lang=zh-cn", "Noto Sans CJK SC"),
        ):
            with self.subTest(pattern=pattern):
                matched = self.match(pattern)
                self.assertEqual(matched[:5], [expected, "1", "5", "True", "False"])

    def test_bundled_harmony_serves_generic_sc_latin_and_missing_ui_aliases(self):
        self.require_harmony()
        for pattern in (
            "sans-serif:lang=en", "sans-serif:lang=zh-cn", "Sans Serif:lang=zh-cn",
            ":family=sans-serif:lang=zh-cn", "sans-serif:lang=zh-cn:charset=4e2d",
            "sans-serif:lang=zh-sg", "Microsoft YaHei:lang=zh-cn",
            "Microsoft YaHei UI:lang=zh-cn", "PingFang SC:lang=zh-cn",
        ):
            with self.subTest(pattern=pattern):
                matched = self.match(pattern, self.harmony_environment)
                self.assertEqual(matched[:5], ["HarmonyOS Sans SC", "1", "5", "True", "False"])

    def test_bundled_harmony_selects_real_regular_medium_and_bold(self):
        self.require_harmony()
        for weight, style, numeric in (("regular", "Regular", "80"), ("medium", "Medium", "100"), ("bold", "Bold", "200")):
            with self.subTest(weight=weight):
                matched = self.match(f"sans-serif:lang=zh-cn:weight={weight}", self.harmony_environment)
                self.assertEqual(matched[0], "HarmonyOS Sans SC")
                self.assertIn(style, matched[6].split(","))
                self.assertEqual(matched[7], numeric)
                self.assertEqual(Path(matched[8]).name, f"HarmonyOS_Sans_SC_{style}.ttf")

    def test_bundled_harmony_preserves_other_cjk_forms_and_explicit_families(self):
        self.require_harmony()
        for pattern, expected in (
            ("sans-serif:lang=ja", "Noto Sans CJK JP"),
            ("sans-serif:lang=zh-tw", "Noto Sans CJK TC"),
            ("sans-serif:lang=zh-hk", "Noto Sans CJK HK"),
            ("sans-serif:lang=ko", "Noto Sans CJK KR"),
            ("Noto Sans:lang=zh-cn", "Noto Sans"),
            ("Noto Sans CJK SC:lang=zh-cn", "Noto Sans CJK SC"),
            ("Noto Sans CJK JP:lang=zh-cn", "Noto Sans CJK JP"),
            ("serif:lang=zh-cn", "Noto Serif CJK SC"),
            ("monospace:lang=zh-cn", "Noto Sans Mono CJK SC"),
        ):
            with self.subTest(pattern=pattern):
                matched = self.match(pattern, self.harmony_environment)
                self.assertEqual(matched[:5], [expected, "1", "5", "True", "False"])
        for pattern in ("sans-serif:lang=ar:charset=645", "sans-serif:lang=he:charset=5d0", "sans-serif:lang=th:charset=e01"):
            with self.subTest(script_fallback=pattern):
                self.assertEqual(self.match(pattern, self.harmony_environment)[0], self.match(pattern)[0])

    def test_misans_is_default_for_simplified_chinese_and_latin(self):
        environment = self.make_environment(with_harmony=True, with_misans=True)
        if self.match("MiSans", environment)[0] != "MiSans":
            self.skipTest("MiSans not installed")
        for weight, style in (("regular", "Regular"), ("medium", "Medium"), ("bold", "Bold")):
            with self.subTest(weight=weight):
                match = self.match(f"sans-serif:lang=zh-cn:weight={weight}", environment)
                self.assertEqual(match[0], "MiSans")
                self.assertEqual(Path(match[-1]).name, f"MiSans-{style}.ttf")
        self.assertEqual(self.match("sans-serif:lang=en", environment)[0], "MiSans")
        self.assertEqual(self.match("sans-serif:lang=ja", environment)[0], "Noto Sans CJK JP")

    def test_chinese_desktop_respects_explicit_cjk_language(self):
        # Exercise the image locale even on CI hosts with no zh_CN locale.
        environment = dict(self.make_environment(with_harmony=True, with_misans=True), FC_LANG="zh-cn")
        for language, family in (("ja", "JP"), ("ko", "KR"), ("zh-tw", "TC"), ("zh-hk", "HK")):
            with self.subTest(language=language):
                self.assertEqual(self.match(f"sans-serif:lang={language}", environment)[0],
                                 f"Noto Sans CJK {family}")
        self.assertEqual(self.match("sans-serif", environment)[0],
                         self.match("sans-serif:lang=zh-cn", environment)[0])

    def test_color_emoji_bitmap_is_preserved(self):
        for environment in (self.environment, self.harmony_environment):
            for pattern in ("Noto Color Emoji", "emoji:charset=1f642", "sans-serif:lang=zh-cn:charset=1f642"):
                with self.subTest(pattern=pattern, harmony=environment is self.harmony_environment):
                    matched = self.match(pattern, environment)
                    self.assertEqual(matched[0], "Noto Color Emoji")
                    self.assertNotEqual(matched[4], "False")
                    self.assertEqual(matched[5], "True")


if __name__ == "__main__":
    unittest.main()
