from pathlib import Path
import unittest

from report_view import render


def luminance(gray):
    channel = gray / 255
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


class ReportAppearanceTests(unittest.TestCase):
    def test_open_report_follows_appearance_with_scripts_disabled(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Requires Playwright with WebKit installed.")

        report = render(
            "weekly",
            "2020-11-22",
            "2020-11-22 09:00",
            {
                "metrics": [["体重", "58 kg"]],
                "nutrition": {
                    "day": "2020-11-22",
                    "items": 1,
                    "rows": [
                        {
                            "name": "饮水",
                            "actual": 1000,
                            "unit": "mL",
                            "percent": 50,
                            "delta": -1000,
                            "status": "低于范围",
                            "goal": {
                                "value": 2000,
                                "fallback": False,
                                "single": True,
                                "source": "2020-11-22",
                                "fetched": "2020-11-22T09:00",
                            },
                        }
                    ],
                },
                "charts": [
                    {"title": "体重", "points": [["周一", 58], ["周二", 59]], "unit": "kg", "note": ""}
                ],
                "techniques": ["杠铃卧推"],
            },
        )
        with sync_playwright() as engines:
            if not Path(engines.webkit.executable_path).is_file():
                self.skipTest("Requires the Playwright WebKit browser.")
            browser = engines.webkit.launch()
            try:
                page = browser.new_page(java_script_enabled=False, offline=True)
                page.set_content(report)
                page.locator("summary").click()
                for scheme in ("light", "dark", "light"):
                    page.emulate_media(color_scheme=scheme, media="screen")
                    for selector, ink, surface, minimum in (
                        ("body", "color", "body", 4.5),
                        (".value", "color", ".card", 4.5),
                        (".nutrition small", "color", ".nutrition article", 4.5),
                        (".track span", "backgroundColor", ".track", 3),
                        (".chart text", "fill", "figure", 4.5),
                        (".chart circle", "fill", "figure", 3),
                        (".chart path[stroke-width]", "stroke", "figure", 3),
                        (".chart path:not([stroke-width])", "stroke", "figure", 3),
                        ("details g[stroke]", "stroke", "details figure", 3),
                        ("details text", "fill", "details figure", 4.5),
                    ):
                        with self.subTest(scheme=scheme, selector=selector):
                            foreground, background = page.evaluate(
                                r"""([element, ink, surface]) => {
                                    const gray = color => Number(color.match(/\d+/)[0]);
                                    return [gray(getComputedStyle(document.querySelector(element))[ink]),
                                        gray(getComputedStyle(document.querySelector(surface)).backgroundColor)];
                                }""",
                                [selector, ink, surface],
                            )
                            self.assertEqual(foreground > background, scheme == "dark")
                            lighter, darker = sorted((foreground, background), reverse=True)
                            self.assertGreaterEqual(
                                (luminance(lighter) + 0.05) / (luminance(darker) + 0.05), minimum
                            )
                    self.assertTrue(page.locator("details").evaluate("element => element.open"))
                page.emulate_media(color_scheme="dark", media="print")
                self.assertEqual(
                    page.locator("body").evaluate("e => getComputedStyle(e).backgroundColor"),
                    "rgb(255, 255, 255)",
                )
            finally:
                browser.close()
