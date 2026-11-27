"""Exercise copy selection without importing the script or contacting Feishu."""

import ast
import copy
import datetime
import io
from pathlib import Path
import re
from contextlib import redirect_stdout
from typing import Optional
import unittest
from unittest.mock import Mock, mock_open


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "module1_v2.py"
CHRISTMAS_SIZES = (
    "2X3", "2X5", "2X6", "2X7", "2X8", "2X10",
    "3X5", "4X6", "5X7", "6X9", "8X10",
)
REGULAR_SIZES = ("2X3", "2X5", "5X7", "8X10")
SKC = "ARF6964-OCHRE BLOOM"
PARENT_SKU = "CHRISTMAS-PARENT-POD"
SHOP = "亚马逊--冬豚--北美（子账号）"
RECORD_ID = "rec_christmas_copy"


def rich_text(text):
    return [{"text": text, "type": "text"}]


def load_copy_functions():
    """Load only named definitions; top-level auth/config code is never run."""
    tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8-sig"))
    function_names = {
        "get_table_data", "get_feishu_field_text", "timestamp_ms_to_datetime",
        "normalize_fixed_size", "get_sized_copy_text", "load_material_fixed_fields",
        "get_guding_info", "get_feishu_multiline_text",
        "replace_product_feature_placeholders", "replace_product_description_placeholders", "m",
        "replace_product_feature_placeholders",
    }
    constant_names = {
        "FIVE_POINTS_APP_TOKEN", "FIVE_POINTS_TABLE_TOKEN", "FIVE_POINTS_TABLE_URL",
        "FIXED_FIELDS_TABLES",
    }
    selected = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in function_names:
            selected.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constant_names
            for target in node.targets
        ):
            selected.append(node)
    namespace = {"datetime": datetime, "Optional": Optional, "re": re}
    exec(
        compile(ast.Module(body=selected, type_ignores=[]), str(SCRIPT_PATH), "exec"),
        namespace,
    )
    return namespace


class ChristmasCopySelectionTests(unittest.TestCase):
    def setUp(self):
        self.namespace = load_copy_functions()
        self.parent_fields = {"卖家 SKU": rich_text(PARENT_SKU)}
        for prefix in ("印花地毯", "26年圣诞", "三明治户外垫"):
            for index in range(1, 6):
                self.parent_fields[f"{prefix}-商品特性{index}"] = rich_text(
                    f"{prefix} bullet {index} #####"
                )
            for field in ("Product Description", "搜索关键词", "设计", "Pattern"):
                self.parent_fields[f"{prefix}-{field}"] = rich_text(f"{prefix} {field}")
            for size in CHRISTMAS_SIZES:
                self.parent_fields[f"{prefix}-商品名称{size}"] = rich_text(
                    f"{prefix} title {size} ##颜色## COLOR #####"
                )
                self.parent_fields[f"{prefix}-Item Highlight {size}"] = rich_text(
                    f"{prefix} highlight {size} ##颜色## color #####"
                )
        for index in range(1, 6):
            self.parent_fields[f"仿羊绒厨房垫-Bullet Point{index}"] = rich_text(
                f"仿羊绒厨房垫 bullet {index} #####"
            )
        for field in ("Product Description", "Generic Keyword", "Style"):
            self.parent_fields[f"仿羊绒厨房垫-{field}"] = rich_text(
                f"仿羊绒厨房垫 {field}"
            )
        for field in ("Item Name", "Item Highlight"):
            self.parent_fields[f'仿羊绒厨房垫-{field} 20 x32" +20 x48"'] = rich_text(
                f"kitchen {field} Pine Green Snowflake"
            )
        self.flower_record = {
            "record_id": "rec_flower",
            "fields": {
                "SKC": rich_text(SKC),
                "父体SKU": rich_text(PARENT_SKU),
                "元素": rich_text("Snowflake"),
                "颜色": rich_text("Pine Green"),
                "材质方向": ["印花地毯"],
                "FBM上架店铺": SHOP,
                "图所在NAS盘地址": rich_text("D:/NAS_download/example"),
                "是否FBM测款": ["北美FBM"],
                "运营团队分配": [{"id": "team_fixture"}],
                "创建日期": 1766543156000,
            },
        }

    def run_selection(self, material="印花地毯圣诞专用", sizes=None, fixed_fields=None, skc=SKC):
        if sizes is None:
            sizes = {
                "印花地毯": REGULAR_SIZES,
                "印花地毯圣诞专用": CHRISTMAS_SIZES,
                "三明治户外垫": ("2.5X8", "3X5", "5X7", "6X9", "8X10", "9X12"),
                "仿羊绒厨房垫": ("20X32-20X48",),
            }[material]
        self.fixed_reader = Mock(return_value={
            size: {"size_text": size, "Size": f"display {size}"} for size in sizes
        })
        parent_record = {
            "record_id": RECORD_ID,
            "_feishu_row_number": 17,
            "fields": copy.deepcopy(self.parent_fields),
        }
        self.copy_reader = Mock(return_value=[parent_record])
        flower_record = copy.deepcopy(self.flower_record)
        flower_record["fields"]["材质方向"] = [
            "印花地毯" if material == "印花地毯圣诞专用" else material
        ]
        self.flower_reader = Mock(return_value={
            "code": 0,
            "data": {"items": [flower_record], "has_more": False},
        })
        self.namespace.update({
            "glv": {"gvar_shop_name": SHOP},
            "tenant_access_token": "offline-test-token",
            "get_five_points_table_data": self.copy_reader,
            "post_feishu_search_with_retry": self.flower_reader,
            "get_guding_info": self.fixed_reader,
        })
        kwargs = {"fixed_fields": fixed_fields} if fixed_fields is not None else {}
        self.output = io.StringIO()
        with redirect_stdout(self.output):
            return self.namespace["get_table_data"](
                material_direction=material, skcs=[skc], **kwargs,
            )[skc]

    def assert_copy_for_sizes(self, data, sizes, prefix):
        actual_sizes = {key for key, value in data.items() if isinstance(value, dict)}
        self.assertEqual(actual_sizes, set(sizes))
        for size in sizes:
            with self.subTest(size=size):
                row = data[size]
                self.assertEqual(
                    row["标题"], f"{prefix} title {size} Pine Green Pine Green Snowflake",
                )
                self.assertEqual(
                    row["副标题"], f"{prefix} highlight {size} Pine Green Pine Green Snowflake",
                )
                for index in range(1, 6):
                    self.assertEqual(row[f"文案{index}"], f"{prefix} bullet {index} Snowflake")
                for output_key, source_key in (
                    ("Product Description", "Product Description"),
                    ("搜索关键词", "搜索关键词"),
                    ("设计", "设计"),
                    ("pattern", "Pattern"),
                ):
                    self.assertEqual(row[output_key], f"{prefix} {source_key}")

    def test_christmas_uses_all_eleven_sizes_and_christmas_copy(self):
        data = self.run_selection()
        self.assert_copy_for_sizes(data, CHRISTMAS_SIZES, "26年圣诞")
        self.assertEqual(data["pskc"], PARENT_SKU)
        self.assertEqual(data["材质方向"], "印花地毯圣诞专用")
        self.copy_reader.assert_called_once_with()
        self.flower_reader.assert_called_once()
        conditions = self.flower_reader.call_args.args[2]["filter"]["conditions"]
        self.assertIn(
            {"field_name": "材质方向", "operator": "is", "value": ["印花地毯"]},
            conditions,
        )

    def test_regular_mode_keeps_four_sizes_and_regular_copy(self):
        data = self.run_selection("印花地毯")
        self.assert_copy_for_sizes(data, REGULAR_SIZES, "印花地毯")
        self.assertEqual(data["材质方向"], "印花地毯")

    def test_missing_christmas_bullet_reports_record_without_regular_fallback(self):
        del self.parent_fields["26年圣诞-商品特性1"]
        with self.assertRaises(KeyError) as raised:
            self.run_selection()
        message = str(raised.exception)
        for expected in (
            "26年圣诞-商品特性1", SKC, PARENT_SKU, RECORD_ID,
            "第 17 行", "tblYg6tDUuMAKsfT", self.namespace["FIVE_POINTS_TABLE_URL"],
        ):
            self.assertIn(expected, message)
            self.assertIn(expected, self.output.getvalue())

    def test_empty_christmas_bullet_does_not_use_regular_bullet(self):
        for empty_value in ([], "", rich_text(" ")):
            with self.subTest(empty_value=empty_value):
                self.parent_fields["26年圣诞-商品特性3"] = empty_value
                with self.assertRaisesRegex(KeyError, "26年圣诞-商品特性3"):
                    self.run_selection()

    def test_optional_christmas_copy_does_not_fall_back_to_regular(self):
        for field in ("Product Description", "搜索关键词", "设计", "Pattern"):
            self.parent_fields[f"26年圣诞-{field}"] = []
        for size in CHRISTMAS_SIZES:
            self.parent_fields[f"26年圣诞-商品名称{size}"] = []
            self.parent_fields[f"26年圣诞-Item Highlight {size}"] = rich_text("")
        data = self.run_selection()
        for size in CHRISTMAS_SIZES:
            with self.subTest(size=size):
                for field in ("标题", "副标题", "Product Description", "搜索关键词", "设计", "pattern"):
                    self.assertEqual(data[size][field], "")

    def test_missing_title_does_not_discard_existing_highlight(self):
        del self.parent_fields["26年圣诞-商品名称2X3"]
        data = self.run_selection()
        self.assertEqual(data["2X3"]["标题"], "")
        self.assertEqual(
            data["2X3"]["副标题"], "26年圣诞 highlight 2X3 Pine Green Pine Green Snowflake",
        )

    def test_fixed_sizes_can_add_new_size_and_remove_old_sizes(self):
        for material, prefix in (
            ("印花地毯", "印花地毯"),
            ("印花地毯圣诞专用", "26年圣诞"),
        ):
            with self.subTest(material=material):
                self.parent_fields[f"{prefix}-商品名称9x12"] = rich_text(
                    f"{prefix} title 9X12 ##颜色## COLOR #####"
                )
                self.parent_fields[f"{prefix}-Item Highlight 9×12"] = rich_text(
                    f"{prefix} highlight 9X12 ##颜色## color #####"
                )
                data = self.run_selection(material, sizes=("9X12", "2X3"))
                self.assert_copy_for_sizes(data, ("9X12", "2X3"), prefix)
                self.assertNotIn("5X7", data)
                self.fixed_reader.assert_called_once_with(
                    tk1=self.namespace["FIVE_POINTS_APP_TOKEN"],
                    tk2=self.namespace["FIXED_FIELDS_TABLES"][material],
                )

    def test_old_flower_titles_do_not_create_extra_sizes(self):
        self.flower_record["fields"]["2X5的标题"] = rich_text("outdated title")
        self.flower_record["fields"]["9X12的标题"] = rich_text("unconfigured title")
        self.flower_record["fields"]["花型设计的标题"] = rich_text("not a size")
        data = self.run_selection("印花地毯", sizes=("2X3",))
        self.assert_copy_for_sizes(data, ("2X3",), "印花地毯")

    def test_kitchen_combination_size_matches_spaced_quoted_copy_fields(self):
        data = self.run_selection("仿羊绒厨房垫")
        self.assertEqual(
            {key for key, value in data.items() if isinstance(value, dict)},
            {"20X32-20X48"},
        )
        self.assertEqual(data["20X32-20X48"]["标题"], "kitchen Item Name Pine Green Snowflake")
        self.assertEqual(
            data["20X32-20X48"]["副标题"], "kitchen Item Highlight Pine Green Snowflake",
        )

    def test_new_kitchen_size_uses_its_own_title_and_highlight(self):
        self.parent_fields['仿羊绒厨房垫-Item Name 20 x32"'] = rich_text("single kitchen title")
        self.parent_fields['仿羊绒厨房垫-Item Highlight 20×32"'] = rich_text("single highlight")
        data = self.run_selection("仿羊绒厨房垫", sizes=("20X32",))
        self.assertEqual(
            {key for key, value in data.items() if isinstance(value, dict)}, {"20X32"},
        )
        self.assertEqual(data["20X32"]["标题"], "single kitchen title")
        self.assertEqual(data["20X32"]["副标题"], "single highlight")
        self.assertNotIn("20X32-20X48", data)

    def test_outdoor_uses_fixed_5x8_without_hardcoded_5x7(self):
        self.parent_fields["三明治户外垫-商品名称 5x8"] = rich_text("outdoor 5x8 title")
        self.parent_fields["三明治户外垫-Item Highlight 5X8"] = rich_text("outdoor 5x8 highlight")
        data = self.run_selection("三明治户外垫", sizes=("5X8",))
        self.assertEqual(
            {key for key, value in data.items() if isinstance(value, dict)}, {"5X8"},
        )
        self.assertEqual(data["5X8"]["标题"], "outdoor 5x8 title")
        self.assertEqual(data["5X8"]["副标题"], "outdoor 5x8 highlight")

    def test_supplied_fixed_fields_snapshot_does_not_reload(self):
        data = self.run_selection(
            "印花地毯", fixed_fields={"4X6": {"size_text": "4X6", "Size": "4 by 6"}},
        )
        self.assert_copy_for_sizes(data, ("4X6",), "印花地毯")
        self.fixed_reader.assert_not_called()

    def test_all_materials_replace_both_tokens_in_every_product_feature(self):
        for material, prefix, point_name in (
            ("印花地毯", "印花地毯", "商品特性"),
            ("印花地毯圣诞专用", "26年圣诞", "商品特性"),
            ("三明治户外垫", "三明治户外垫", "商品特性"),
            ("仿羊绒厨房垫", "仿羊绒厨房垫", "Bullet Point"),
        ):
            with self.subTest(material=material):
                for index in range(1, 6):
                    # Both placeholders span rich-text fragments; later fragments
                    # also contain line breaks and repeated placeholders.
                    self.parent_fields[f"{prefix}-{point_name}{index}"] = (
                        rich_text(f"{index}: ##颜")
                        + rich_text("色## / ##")
                        + rich_text("###\nCOLOR stays / ##颜色## / #####\nlast line")
                    )
                data = self.run_selection(material)
                for size, row in data.items():
                    if not isinstance(row, dict):
                        continue
                    for index in range(1, 6):
                        with self.subTest(size=size, point=index):
                            self.assertEqual(
                                row[f"文案{index}"],
                                f"{index}: Pine Green / Snowflake\n"
                                "COLOR stays / Pine Green / Snowflake\nlast line",
                            )

    def test_product_features_without_placeholders_are_unchanged(self):
        texts = (
            "  COLOR and color remain  ", "First line\nSecond line",
            "Product colors include Pine Green", "花型与颜色为纯文本", "Simple text",
        )
        for index, text in enumerate(texts, 1):
            self.parent_fields[f"印花地毯-商品特性{index}"] = rich_text(text)
        data = self.run_selection("印花地毯")
        for size in REGULAR_SIZES:
            for index, text in enumerate(texts, 1):
                self.assertEqual(data[size][f"文案{index}"], text)

    def test_each_skc_uses_its_own_color_and_element(self):
        for index in range(1, 6):
            self.parent_fields[f"印花地毯-商品特性{index}"] = rich_text(
                "##颜色## / #####"
            )
        first = self.run_selection("印花地毯", sizes=("2X3",))
        second_skc = "SECOND-SKC"
        self.flower_record["fields"].update({
            "SKC": rich_text(second_skc),
            "颜色": rich_text("Ruby Red"),
            "元素": rich_text("Christmas Tree"),
        })
        second = self.run_selection("印花地毯", sizes=("2X3",), skc=second_skc)
        for index in range(1, 6):
            self.assertEqual(first["2X3"][f"文案{index}"], "Pine Green / Snowflake")
            self.assertEqual(second["2X3"][f"文案{index}"], "Ruby Red / Christmas Tree")

    def test_feature_color_and_element_support_all_feishu_text_shapes(self):
        shapes = (
            ("Pine Green", "Snowflake", "Pine Green", "Snowflake"),
            ({"text": "Ruby Red"}, {"text": "Tree"}, "Ruby Red", "Tree"),
            ({"name": "Ocean Blue"}, {"name": "Floral"}, "Ocean Blue", "Floral"),
            (rich_text("Pine ") + rich_text("Green"),
             rich_text("Snow") + rich_text("flake"), "Pine Green", "Snowflake"),
            (None, None, "", ""), ([], [], "", ""), ({}, {}, "", ""),
            ("", "", "", ""),
        )
        for index in range(1, 6):
            self.parent_fields[f"26年圣诞-商品特性{index}"] = rich_text(
                "color=##颜色##; element=#####; COLOR"
            )
        for color_value, element_value, color, element in shapes:
            with self.subTest(color_value=color_value, element_value=element_value):
                self.flower_record["fields"]["颜色"] = color_value
                self.flower_record["fields"]["元素"] = element_value
                data = self.run_selection(sizes=("2X3",))
                for index in range(1, 6):
                    self.assertEqual(
                        data["2X3"][f"文案{index}"],
                        f"color={color}; element={element}; COLOR",
                    )

    def test_missing_color_and_element_do_not_crash_product_feature_replacement(self):
        self.flower_record["fields"].pop("颜色")
        self.flower_record["fields"].pop("元素")
        for index in range(1, 6):
            self.parent_fields[f"26年圣诞-商品特性{index}"] = rich_text(
                "##颜色## / ##### / COLOR"
            )
        data = self.run_selection(sizes=("2X3",))
        for index in range(1, 6):
            self.assertEqual(data["2X3"][f"文案{index}"], " /  / COLOR")

    def test_feature_helper_keeps_special_replacement_characters_literal(self):
        replace = self.namespace["replace_product_feature_placeholders"]
        color = r"Blue\\Green/$1"
        element = r"Tree\\1/$2"
        text = "##颜色## / #####\nCOLOR / ##颜色## / #####"
        self.assertEqual(
            replace(text, color, element),
            f"{color} / {element}\nCOLOR / {color} / {element}",
        )

    def test_feature_helper_does_not_replace_tokens_inside_inserted_values(self):
        replace = self.namespace["replace_product_feature_placeholders"]
        self.assertEqual(
            replace("##颜色## / #####", "Blue #####", "Tree ##颜色##"),
            "Blue ##### / Tree ##颜色##",
        )


class MaterialFixedFieldTests(unittest.TestCase):
    def setUp(self):
        self.namespace = load_copy_functions()
        self.namespace["glv"] = {"gvar_shop_name": SHOP}

    def mock_table_records(self, records):
        reader = Mock(side_effect=[
            [{"fields": {"店铺": rich_text(SHOP), "品牌": rich_text("GENIMO")}}],
            records,
        ])
        self.namespace["get_all_table_data"] = reader
        return reader

    def test_material_routes_to_its_own_fixed_field_table(self):
        expected_tables = {
            "印花地毯": "tblNqTrr56XFMxYJ",
            "印花地毯圣诞专用": "tblxg4at2pg6lnyU",
            "仿羊绒厨房垫": "tbl18dyMkn1KS8KH",
            "三明治户外垫": "tblCffxAeXGnocAY",
        }
        for material, table in expected_tables.items():
            with self.subTest(material=material):
                reader = Mock(return_value={"2X3": {"Size": "2 feet by 3 feet"}})
                self.namespace["get_guding_info"] = reader
                result = self.namespace["load_material_fixed_fields"](material)
                reader.assert_called_once_with(
                    tk1=self.namespace["FIVE_POINTS_APP_TOKEN"], tk2=table,
                )
                self.assertEqual(result["2X3"]["商品尺寸"], "2 feet by 3 feet")

    def test_empty_enabled_fixed_table_reports_material(self):
        self.namespace["get_guding_info"] = Mock(return_value={})
        with self.assertRaises(ValueError) as raised:
            self.namespace["load_material_fixed_fields"]("三明治户外垫")
        self.assertIn("三明治户外垫", str(raised.exception))

    def test_existing_product_size_without_size_alias_is_preserved(self):
        self.namespace["get_guding_info"] = Mock(return_value={
            "2X3": {"商品尺寸": "specific product size"},
        })
        result = self.namespace["load_material_fixed_fields"]("印花地毯")
        self.assertEqual(result["2X3"]["商品尺寸"], "specific product size")

    def test_size_normalization(self):
        normalize = self.namespace["normalize_fixed_size"]
        for raw, expected in (
            ("  2 x 3 \t", "2X3"),
            ("2.5×8", "2.5X8"),
            ('20 x32" ＋20 x48"', "20X32-20X48"),
            ("20X32-20X48", "20X32-20X48"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize(raw), expected)

    def test_only_enabled_rows_and_normalized_size_text_are_used(self):
        self.mock_table_records([
            {"record_id": "rec_enabled", "fields": {
                "是否取用": "是", "size_text": rich_text(" 2 × 3 "), "Size": "size 2x3",
            }},
            {"record_id": "rec_disabled", "fields": {
                "是否取用": "否", "size_text": rich_text("5X7"),
            }},
            {"record_id": "rec_no_switch", "fields": {"size_text": rich_text("8X10")}},
            {"record_id": "rec_disabled_empty", "fields": {"是否取用": "否"}},
            {"record_id": "rec_kitchen", "fields": {
                "是否取用": "是", "size_text": '20 x32" +20 x48"',
            }},
            {"record_id": "rec_dict_size", "fields": {
                "是否取用": "是", "size_text": {"text": " 9x12 "},
            }},
        ])
        with redirect_stdout(io.StringIO()):
            result = self.namespace["get_guding_info"](tk2="tblFixedTest")
        self.assertEqual(list(result), ["2X3", "20X32-20X48", "9X12"])
        for row in result.values():
            self.assertEqual(row["品牌"], "GENIMO")

    def test_enabled_blank_size_identifies_table_and_record(self):
        for fields in ({"是否取用": "是"}, {"是否取用": "是", "size_text": rich_text(" \t")}):
            with self.subTest(fields=fields):
                self.mock_table_records([{"record_id": "rec_missing_size", "fields": fields}])
                with redirect_stdout(io.StringIO()), self.assertRaises(ValueError) as raised:
                    self.namespace["get_guding_info"](tk2="tblFixedTest")
                for expected in ("size_text", "tblFixedTest", "rec_missing_size"):
                    self.assertIn(expected, str(raised.exception))

    def test_duplicate_normalized_sizes_keep_last_row(self):
        self.mock_table_records([
            {"fields": {"是否取用": "是", "size_text": rich_text("2x3"), "Size": "first"}},
            {"fields": {"是否取用": "是", "size_text": rich_text(" 2 × 3 "), "Size": "last"}},
        ])
        with redirect_stdout(io.StringIO()):
            result = self.namespace["get_guding_info"](tk2="tblFixedTest")
        self.assertEqual(list(result), ["2X3"])
        self.assertEqual(result["2X3"]["Size"], "last")

    def read_care_fields(self, care1, care2, **other_fields):
        self.mock_table_records([{
            "record_id": "rec_multiline_care",
            "fields": {
                "是否取用": "是", "size_text": rich_text("2X3"),
                "Care Instructions1": care1,
                "Care Instructions2": care2,
                **other_fields,
            },
        }])
        with redirect_stdout(io.StringIO()):
            return self.namespace["get_guding_info"](tk2="tblFixedTest")["2X3"]

    def test_care_instructions_join_all_rich_text_fragments_and_line_breaks(self):
        result = self.read_care_fields(
            rich_text("Machine wash") + rich_text("\n") + rich_text("Do not bleach"),
            rich_text("Vacuum regularly") + rich_text("\r\n") + rich_text("Air dry"),
        )
        self.assertEqual(result["Care Instructions1"], "Machine wash\nDo not bleach")
        self.assertEqual(result["Care Instructions2"], "Vacuum regularly\r\nAir dry")

    def test_care_instructions_preserve_lines_inside_one_fragment(self):
        first = "\nMachine wash\nDo not bleach\n"
        second = "  Vacuum regularly\r\nAir dry  "
        result = self.read_care_fields(rich_text(first), rich_text(second))
        self.assertEqual(result["Care Instructions1"], first)
        self.assertEqual(result["Care Instructions2"], second)

    def test_care_instructions_keep_content_after_empty_first_fragment(self):
        result = self.read_care_fields(
            rich_text("") + rich_text("Machine wash") + rich_text("\nAir dry"),
            [None, {}, {"name": "Do not bleach"}, "\n", "Air dry"],
        )
        self.assertEqual(result["Care Instructions1"], "Machine wash\nAir dry")
        self.assertEqual(result["Care Instructions2"], "Do not bleach\nAir dry")

    def test_care_instructions_support_scalar_dictionary_and_empty_values(self):
        for value, expected in (
            ("Machine wash\nAir dry", "Machine wash\nAir dry"),
            ({"text": "Machine wash\nAir dry"}, "Machine wash\nAir dry"),
            ({"name": "Do not bleach\r\nAir dry"}, "Do not bleach\r\nAir dry"),
            ("", ""), ([], ""), ({}, ""), (None, ""), (0, "0"),
        ):
            with self.subTest(value=value):
                result = self.read_care_fields(value, value)
                self.assertEqual(result["Care Instructions1"], expected)
                self.assertEqual(result["Care Instructions2"], expected)

    def test_care_join_does_not_insert_line_breaks_or_change_other_fields(self):
        result = self.read_care_fields(
            rich_text("Machine ") + rich_text("wash"),
            ["Air ", {"name": "dry"}],
            **{"普通字段": rich_text("first") + rich_text("\nsecond")},
        )
        self.assertEqual(result["Care Instructions1"], "Machine wash")
        self.assertEqual(result["Care Instructions2"], "Air dry")
        self.assertEqual(result["普通字段"], "first")

    def test_parent_batches_share_one_fixed_field_snapshot_per_shop(self):
        shops = [SHOP, "亚马逊--岚风（子账号）"]
        snapshots = [
            {"2X3": {"Size": "2 by 3", "品牌": "GENIMO"}},
            {"2X3": {"Size": "2 by 3", "品牌": "Bavni"}},
        ]
        load_fixed = Mock(side_effect=snapshots)
        load_copy = Mock(return_value={
            SKC: {"pskc": "PARENT-A"},
            "SECOND-SKC": {"pskc": "PARENT-B"},
        })
        generate = Mock(return_value="offline-output.xlsx")
        self.namespace.update({
            "glv": {"gvar_shop_name": SHOP, "gvar_shop_name_list": shops},
            "load_material_fixed_fields": load_fixed,
            "get_table_data": load_copy,
            "_generate_single_shop": generate,
            "os": Mock(),
            "open": mock_open(read_data=f"{SKC}\nSECOND-SKC\n"),
        })
        with redirect_stdout(io.StringIO()):
            self.namespace["m"](test_mode=True, material_direction="印花地毯")
        self.assertEqual(load_fixed.call_count, 2)
        self.assertEqual(generate.call_count, 4)
        for index, call in enumerate(load_copy.call_args_list):
            self.assertIs(call.kwargs["fixed_fields"], snapshots[index])
        for index, call in enumerate(generate.call_args_list):
            self.assertIs(call.kwargs["fixed_fields"], snapshots[index // 2])
        self.assertEqual(self.namespace["glv"]["gvar_shop_name"], SHOP)


if __name__ == "__main__":
    unittest.main()
