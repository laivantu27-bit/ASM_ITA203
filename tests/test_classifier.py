import unittest

from app.classifier import classify_priority


class ClassifierTests(unittest.TestCase):
    def test_explicit_delivery_deadlines_follow_day_thresholds(self):
        cases = (
            ("Cần giao trong ngày", "High"),
            ("Tôi cần gấp trong vòng 1 ngày", "High"),
            ("Tôi cần trong hai ngày", "High"),
            ("Cần nhận trong vòng 0 - 24h", "High"),
            ("Cần nhận trong vòng 48 giờ", "High"),
            ("Cần giao trong 72 giờ", "High"),
            ("Cần giao trong 73 giờ", "Medium"),
            ("Cần trong 169 giờ", "Low"),
            ("Tôi cần gấp trong vòng 3 ngày", "High"),
            ("Tôi cần gấp trong vòng 4 ngày", "Medium"),
            ("Tôi cần trong 1 tuần", "Medium"),
            ("Tôi cần trong một tuần", "Medium"),
            ("Cần nhận hàng trong ba ngày", "High"),
            ("Cần gấp trong bốn ngày", "Medium"),
            ("Tôi cần nhận hàng trong vòng 7 ngày", "Medium"),
            ("Tôi cần nhận hàng trong vòng 8 ngày", "Low"),
            ("Tôi cần hàng trong 2 tuần", "Low"),
            ("Cần giao trong 1 đến 2 ngày", "High"),
            ("Cần giao trong 1 đến 3 ngày", "High"),
            ("Cần giao trong 3 đến 7 ngày", "Medium"),
            ("Cần giao trong 3 đến 5 ngày", "Medium"),
            ("Cần giao trong 2 tuần nhưng không gấp", "Low"),
            ("Không gấp nhưng cần nhận hàng trong 2 ngày", "High"),
            ("Không cần gấp, giao trong tuần này", "Medium"),
            ("Hàng không bị lỗi, cần trong 8 ngày", "Low"),
        )
        for description, expected in cases:
            with self.subTest(description=description):
                self.assertEqual(classify_priority(description), expected)

    def test_urgent_incidents_override_deadline_and_standard_shipping_is_low(self):
        self.assertEqual(
            classify_priority("Sản phẩm bị lỗi, cần đổi trong vòng 10 ngày"),
            "High",
        )
        self.assertEqual(
            classify_priority("Giao tiêu chuẩn 3 đến 5 ngày, không cần gấp"),
            "Low",
        )

    def test_classifier_predicts_all_supported_priorities(self):
        self.assertEqual(
            classify_priority("urgent replacement for a broken device needed today"), "High"
        )
        self.assertEqual(
            classify_priority("please update the delivery address before dispatch"), "Medium"
        )
        self.assertEqual(
            classify_priority("no rush, this routine order can arrive next month"), "Low"
        )


if __name__ == "__main__":
    unittest.main()
