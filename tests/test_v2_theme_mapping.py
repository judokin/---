"""Verify Theme mapping without importing xlwings or opening Excel."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "v2.py"


class ThemeMappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8-sig"))
        process = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                       and node.name == "process_file")

        def assignment_index(name):
            return next(index for index, node in enumerate(process.body)
                        if isinstance(node, ast.Assign) and any(
                            isinstance(target, ast.Name) and target.id == name
                            for target in node.targets))

        mapping_nodes = process.body[
            assignment_index("feishu_to_template_mapping"):assignment_index("col_mapping")
        ]
        cls.mapping_code = compile(
            ast.Module(body=mapping_nodes, type_ignores=[]), str(SCRIPT_PATH), "exec"
        )
        write_loop = next(node for node in process.body if isinstance(node, ast.For)
                          and isinstance(node.target, ast.Tuple)
                          and [item.id for item in node.target.elts] == ["row_idx", "row_data"])
        cls.write_code = compile(
            ast.Module(body=[write_loop], type_ignores=[]), str(SCRIPT_PATH), "exec"
        )

    def load_mapping(self, material, store):
        namespace = {
            "material_direction": material, "store_name": store,
            "print": lambda *args, **kwargs: None,
        }
        exec(self.mapping_code, namespace)
        return namespace["feishu_to_template_mapping"]

    def test_theme_is_bg_for_every_material_and_store(self):
        for material in ("印花地毯", "印花地毯圣诞专用", "仿羊绒厨房垫", "三明治户外垫"):
            for store in (
                "亚马逊--冬豚--北美（子账号）", "亚马逊--岚风（子账号）",
                "亚马逊--灿东（子账号）", "亚马逊-北蓉-北美（子账号）",
            ):
                with self.subTest(material=material, store=store):
                    self.assertEqual(self.load_mapping(material, store)["Theme"], "BG")

    def write_bg(self, fields):
        mapping = self.load_mapping("仿羊绒厨房垫", "亚马逊--冬豚--北美（子账号）")
        headers = list(fields)
        namespace = {
            "print": lambda *args, **kwargs: None,
            "pd": SimpleNamespace(isna=lambda value: value is None or value != value),
            "data_values": [list(fields.values())],
            "write_matrix": [[None] * 59],
            "col_mapping": [
                (header, headers.index(header), target, 59)
                for header, target in mapping.items() if header in fields and target == "BG"
            ],
        }
        exec(self.write_code, namespace)
        return namespace["write_matrix"][0][58]

    def test_theme_overrides_theme1_regardless_of_input_column_order(self):
        self.assertEqual(self.write_bg({"Theme": "Christmas", "Theme1": "Old"}), "Christmas")
        self.assertEqual(self.write_bg({"Theme1": "Old", "Theme": "Christmas"}), "Christmas")

    def test_empty_theme_preserves_theme1_fallback(self):
        for empty in (None, "", float("nan")):
            with self.subTest(empty=empty):
                self.assertEqual(self.write_bg({"Theme": empty, "Theme1": "Old"}), "Old")
        self.assertEqual(self.write_bg({"Theme1": "Old"}), "Old")

    def test_theme_without_legacy_field_is_written(self):
        self.assertEqual(self.write_bg({"Theme": "Christmas"}), "Christmas")


if __name__ == "__main__":
    unittest.main()
