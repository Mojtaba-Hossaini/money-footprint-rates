import unittest
from decimal import Decimal

import crawl


class ParseTest(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(crawl.parse_number("2,928,900"), Decimal("2928900"))
        self.assertEqual(crawl.parse_number("3,567.16"), Decimal("3567.16"))
        self.assertEqual(crawl.parse_number(43.5), Decimal("43.5"))
        for bad in ("", "-", "0", "-5", "abc", None, True, "NaN", "Infinity"):
            self.assertIsNone(crawl.parse_number(bad), bad)

    def test_text_is_plain_and_bounded(self):
        self.assertEqual(crawl.to_text(Decimal("2928900") / 10), "292890")
        self.assertEqual(crawl.to_text(Decimal("1881") / 10), "188.1")
        self.assertEqual(crawl.to_text(Decimal("0.123456789")), "0.12345679")
        self.assertEqual(crawl.to_text(Decimal("1E+3")), "1000")

    def test_tehran_day(self):
        # 2026-11-26 00:00 Tehran is 2026-11-25 20:30 UTC.
        self.assertEqual(crawl.tehran_day_start("2026/11/26"), 1795638600)
        self.assertEqual(crawl.today_tehran_start(1795638600 + 5), 1795638600)
        self.assertEqual(crawl.today_tehran_start(1795638600 - 5), 1795638600 - 86400)


class SourceTest(unittest.TestCase):
    def test_tgju_latest_in_toman_and_usd(self):
        root = {"current": {"price_dollar_rl": {"p": "2,928,900"}, "ons": {"p": "3,567.16"}, "sekee": {"p": "x"}}}
        values = crawl.tgju_latest_values(root)
        self.assertEqual(values["USD"], Decimal("292890"))
        self.assertEqual(values["XAU"], Decimal("3567.16"))
        self.assertNotIn("COIN-IMAMI", values)

    def test_exchanges(self):
        self.assertEqual(crawl.nobitex_usdt({"stats": {"usdt-rls": {"latest": "2978750"}}}), Decimal("297875"))
        self.assertEqual(crawl.wallex_usdt({"result": {"ask": [{"price": "297900"}]}}), Decimal("297900"))
        self.assertIsNone(crawl.nobitex_usdt({}))
        self.assertIsNone(crawl.wallex_usdt({"result": {"ask": []}}))

    def test_median_and_jump_guard(self):
        self.assertEqual(crawl.combine("USDT", [Decimal(1), Decimal(3), Decimal(2)]), Decimal(2))
        self.assertIsNone(crawl.combine("USDT", []))
        self.assertTrue(crawl.accept("USD", Decimal(150), Decimal(100)))
        self.assertFalse(crawl.accept("USD", Decimal(250), Decimal(100)))
        self.assertFalse(crawl.accept("USD", Decimal(40), Decimal(100)))
        self.assertTrue(crawl.accept("USD", Decimal(40), None))


class HistoryTest(unittest.TestCase):
    def test_rows_and_merge(self):
        root = {"data": [
            ["2,938,900", "2,925,500", "2,958,900", "2,928,900", "-", "-", "2026/11/26", "1405/09/05"],
            ["2,840,800", "2,838,900", "2,938,900", "2,928,800", "-", "-", "2026/11/25", "1405/09/04"],
            ["bad"],
            ["1", "1", "1", "1", "-", "-", "not a date", "-"],
        ]}
        rows = crawl.tgju_history_rows(root, rial=True)
        self.assertEqual(rows, {1795638600: "292890", 1795552200: "292880"})
        old = {"t": [1795465800, 1795552200], "c": ["290000", "1"]}
        merged = crawl.merge_history(old, rows, 1795725000, "293000")
        self.assertEqual(list(merged), [1795465800, 1795552200, 1795638600, 1795725000])
        self.assertEqual(merged[1795552200], "292880")  # the source wins over an old row
        self.assertEqual(merged[1795725000], "293000")

    def test_history_is_capped(self):
        rows = {i * 86400: "1" for i in range(400)}
        merged = crawl.merge_history({}, rows, 400 * 86400, None)
        self.assertEqual(len(merged), crawl.HISTORY_ROWS)
        self.assertEqual(list(merged)[-1], 399 * 86400)


if __name__ == "__main__":
    unittest.main()
