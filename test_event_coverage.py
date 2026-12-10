"""Check that shared product-plan facts identify the same report."""

from unittest import TestCase

from event_coverage import product_plan_key


class ProductPlanKeyTests(TestCase):
    english = (
        'Amazon SVP Panos Panay says the company plans "a whole slew of new devices" over the coming years, '
        'including a push into mobile AI gadgets "for sure" in 2027 (Mark Gurman/Bloomberg)'
    )
    chinese = '亚马逊计划从2027年开始推出“一系列”移动Alexa AI设备。（彭博）'

    def key(self, title):
        return product_plan_key({"title": title, "published_at": "2026-12-10T11:01:52+00:00"})

    def test_same_bloomberg_report_with_distinct_headlines(self):
        expected = ("bloomberg.com", "amazon", "planned mobile AI device launch", "2027")
        self.assertEqual(self.key(self.english), expected)
        self.assertEqual(self.key(self.chinese), expected)

    def test_keeps_year_company_and_outlet_in_the_key(self):
        baseline = self.key(self.chinese)
        for title in (self.chinese.replace("2027", "2028"), self.chinese.replace("亚马逊", "谷歌"),
                      self.chinese.replace("彭博", "路透")):
            with self.subTest(title=title):
                self.assertIsNotNone(self.key(title))
                self.assertNotEqual(self.key(title), baseline)

    def test_requires_an_explicit_single_attribution_and_launch_year(self):
        for title in (self.chinese.replace("（彭博）", ""), self.chinese.replace("彭博", "彭博/路透"),
                      self.chinese.replace("2027年", "2027或2028年"), self.chinese.replace("2027", "2025"),
                      self.english.replace("in 2027", "to beat its 2027 targets"),
                      'Amazon plans to launch mobile AI devices in 2027, according to Reuters (Bloomberg)'):
            with self.subTest(title=title):
                self.assertIsNone(self.key(title))

    def test_rejects_other_actions_and_products(self):
        for title in (
            "亚马逊已推出一系列移动AI设备，计划在2027年扩大销售。（彭博）",
            "亚马逊否认计划从2027年开始推出移动AI设备。（彭博）",
            "亚马逊可能计划从2027年开始推出移动AI设备。（彭博）",
            "Amazon denies it plans to launch mobile AI devices in 2027 (Bloomberg)",
            "Amazon plans to bring AI translation to existing mobile devices in 2027 (Bloomberg)",
            "Amazon plans to launch mobile phones in 2027 as part of its AI strategy (Bloomberg)",
            "Amazon plans to launch mobile AI software in 2027 (Bloomberg)",
        ):
            with self.subTest(title=title):
                self.assertIsNone(self.key(title))
