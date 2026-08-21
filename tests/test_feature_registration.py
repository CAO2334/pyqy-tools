import ast
import os
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from IconFallbacks import fallback_icon_text


class FeatureRegistrationTests(unittest.TestCase):
    def test_game_library_wrapper_is_discoverable(self):
        module_path = os.path.join(
            PROJECT_ROOT,
            "modules",
            "feature_game_manager.py",
        )
        with open(module_path, "r", encoding="utf-8") as source_file:
            tree = ast.parse(source_file.read(), filename=module_path)

        feature_function = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "get_feature"
        )
        return_node = next(
            node
            for node in feature_function.body
            if isinstance(node, ast.Return)
        )
        feature_dict = return_node.value
        self.assertIsInstance(feature_dict, ast.Dict)

        feature_info = {}
        for key_node, value_node in zip(feature_dict.keys, feature_dict.values):
            key = ast.literal_eval(key_node)
            if isinstance(value_node, ast.Name):
                feature_info[key] = value_node.id
            else:
                feature_info[key] = ast.literal_eval(value_node)

        self.assertEqual(feature_info["name"], "游戏库")
        self.assertEqual(feature_info["category"], "娱乐")
        self.assertEqual(feature_info["widget"], "GameLibraryWidget")

    def test_missing_feature_icons_have_readable_fallbacks(self):
        self.assertEqual(fallback_icon_text("游戏库"), "🎮")
        self.assertEqual(fallback_icon_text("网页爬虫"), "🕸️")
        self.assertEqual(fallback_icon_text("未知功能"), "🛠️")

    def test_missing_category_icons_have_readable_fallbacks(self):
        self.assertEqual(fallback_icon_text("娱乐", category=True), "🎮")
        self.assertEqual(fallback_icon_text("未知分类", category=True), "📦")


if __name__ == "__main__":
    unittest.main()
