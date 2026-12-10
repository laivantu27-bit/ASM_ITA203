import unittest

from app.classifier import classify_priority


class ClassifierTests(unittest.TestCase):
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
