"""Offline regression tests for database-configured Excel image ordering."""

from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import pandas as pd

import pg_v2_set_excel_by_skc_size as images
import pg_set_excel_by_skc_size as common


VERSION_NAME = "2026圣诞专题v1"
SKC = "ARB7119-SAFFRON BLOOM"
CONFIG_PATH = Path("unused-test-pg.config")


def empty_rules():
    return {
        slot: {"primary": "留空", "alternatives": [], "type": "不写入"}
        for slot in images.IMAGE_COLUMNS
    }


def rules_for(*names):
    rules = empty_rules()
    for slot, name in zip(images.IMAGE_COLUMNS, names):
        # Filename-only custom rules need no source field.
        rules[slot] = {"primary": name, "alternatives": [], "type": "优先匹配"}
    rules["样本图片 URL"] = {"primary": "Swatch", "alternatives": [], "type": "优先匹配"}
    return rules


def version_for(rules_by_size=None):
    return {
        "version_name": VERSION_NAME,
        "platform": "amazon",
        "material_direction": images.RUG_MATERIAL,
        "rules_by_size": rules_by_size or {
            "2X3": rules_for("封面图2X3门口", "封面图5X7客厅"),
            "5X7": rules_for("封面图5X7客厅", "封面图2X3门口"),
        },
    }


def image_frame():
    return pd.DataFrame([
        {"文件名": "ARB7119-2 × 3 门口.jpg", "图片地址": "https://images.test/door.jpg"},
        {"文件名": "ARB7119-封面图5x7客厅.jpg", "图片地址": "https://images.test/living.jpg"},
        {"文件名": "ARB7119-sWaTcH.jpg", "图片地址": "https://images.test/swatch.jpg"},
    ])


def typed_image_frame():
    frame = image_frame()
    frame["尺寸"] = ["2X3", "5X7", "特殊"]
    frame["图片类型"] = ["主图片", "主图片", "样本图片"]
    return pd.concat([frame, pd.DataFrame([{
        "文件名": "ARB7119-白底图2X3.jpg", "图片地址": "https://images.test/white.jpg",
        "尺寸": "2X3", "图片类型": "白底图",
    }])], ignore_index=True)


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(
            images.psycopg2, "connect", side_effect=AssertionError("No real database calls")
        ))
        self.enterContext(patch.object(
            images, "urlopen", side_effect=AssertionError("No real notification calls")
        ))


class GenericDatabaseRuleTests(unittest.TestCase):
    def test_white_swatch_fallback_and_primary_priority(self):
        rules = empty_rules()
        rules['样本图片 URL'] = {'primary': '5X7 && 白底 && -V', 'alternatives': ['_白底图_switch.jpg'], 'type': '优先匹配'}
        name = 'ARC2033-OCHREDOT_ARC2033-OCHREDOT-5X7FT-ALL-白底-V1.jpg'
        frame = pd.DataFrame([
            {'文件名': name.replace('5X7', '8X10'), '图片地址': 'wrong'},
            {'文件名': name, '图片地址': 'v1'},
            {'文件名': name.replace('V1', 'V3'), '图片地址': 'v3'},
        ])
        self.assertEqual(images.version_image_values(frame, rules, '2X3')[0]['样本图片 URL'], 'v3')
        frame.loc[len(frame)] = ['ARC2033-OCHREDOT_白底图_switch.jpg', 'primary']
        self.assertEqual(images.version_image_values(frame, rules, '2X3')[0]['样本图片 URL'], 'v3')

    def test_metadata_alternatives_and_positions(self):
        frame = typed_image_frame()
        rules = empty_rules()
        rules['主图片 URL'] = {'primary':'5X7 或 120X170 主图片1','alternatives':[],'type':'尺寸+类型'}
        rules['其他图片 URL1'] = {'primary':'2X3 白底图','alternatives':[],'type':'尺寸+类型'}
        values, required = images.version_image_values(frame, rules, '6X9')
        self.assertEqual(values['主图片 URL'], 'https://images.test/living.jpg')
        self.assertEqual(values['其他图片 URL1'], 'https://images.test/white.jpg')
        self.assertEqual(set(required), {'主图片 URL','其他图片 URL1'})

    def test_sizes_are_database_defined_and_unconfigured_size_stops(self):
        version = version_for({'7X11': rules_for('Custom')})
        self.assertEqual(images.rules_for_size(version,'7x11')['主图片 URL']['primary'],'Custom')
        with self.assertRaises(ValueError):
            images.rules_for_size(version,'6X9')
        version['rules_by_size']['全部尺寸'] = rules_for('Shared')
        self.assertEqual(images.rules_for_size(version,'6X9')['主图片 URL']['primary'],'Shared')

    def test_check_reads_new_database_sizes_without_code_changes(self):
        version = version_for({'7X11': rules_for('封面图5X7客厅')})
        with patch.object(images,'load_enabled_image_version',return_value=version), patch.object(common,'load_image_data_from_pg',return_value={SKC:typed_image_frame()}):
            result = common.check_skc_image_completeness([SKC], images.RUG_MATERIAL, CONFIG_PATH)
        self.assertEqual(result['checked_sizes'],['7X11'])
        self.assertEqual(result['missing_image_details'],[])


class DatabaseImageLoadingTests(OfflineTestCase):
    def test_image_query_binds_skcs_and_decodes_url_filename_without_inferred_fields(self):
        literal_skc = "literal' OR TRUE --"
        skcs = [SKC, literal_skc]
        filename = "封面图2X3门口.jpg"
        encoded_url = "https://images.test/folder/" + quote(filename) + "?token=test"
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [
            (SKC, "outdated.jpg", encoded_url, '2X3', '主图片'),
            (literal_skc, "fallback.jpg", "https://images.test", '5X7', '主图片'),
        ]
        with patch.object(common, "load_pg_config", return_value={}), \
             patch.object(images.psycopg2, "connect", return_value=connection):
            result = images.load_image_data_from_pg(skcs, CONFIG_PATH)
        query_call = next(
            call for call in cursor.execute.call_args_list
            if "ods_fbm_image_upload" in call.args[0]
        )
        query, parameters = query_call.args
        self.assertIn("skc = ANY(%s)", query)
        self.assertNotIn(literal_skc, query)
        self.assertEqual(parameters, (skcs,))
        connection.set_session.assert_called_once_with(readonly=True)
        self.assertEqual(set(result), set(skcs))
        self.assertEqual(result[SKC].columns.tolist(), ["SKC", "文件名", "图片地址", "尺寸", "图片类型"])
        self.assertEqual(result[SKC].iloc[0]["文件名"], filename)
        self.assertEqual(result[SKC].iloc[0]["图片地址"], encoded_url)
        self.assertEqual(result[literal_skc].iloc[0]["文件名"], "fallback.jpg")


class EnabledVersionTests(OfflineTestCase):
    def config(self):
        return {
            "slot_order": images.IMAGE_COLUMNS.copy(),
            "groups": [
                {"sizes": ["2 x 3", "2X5FT"], "rules": rules_for("封面图2X3门口")},
                {"sizes": ["5×7"], "rules": rules_for("5X7客厅")},
            ],
        }

    def load(self, rows, name=VERSION_NAME):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(*row, name, images.RUG_MATERIAL) for row in rows]
        with patch.object(images, "load_pg_config", return_value={}), patch.object(
            images.psycopg2, "connect", return_value=connection
        ):
            result = images.load_enabled_image_version(name, CONFIG_PATH)
        return result, cursor

    def test_load_requires_enabled_unique_version_in_amazon_rug_scope(self):
        result, cursor = self.load([(1, self.config())])
        calls = [call for call in cursor.execute.call_args_list if "listing_image_versions" in call.args[0]]
        self.assertEqual(len(calls), 1)
        query, params = calls[0].args
        self.assertRegex(query.lower(), r"is_enabled\s*=\s*true")
        self.assertIn("version_name", query)
        self.assertIn("platform", query)
        self.assertIn("material_direction", query)
        self.assertEqual(params, (VERSION_NAME, VERSION_NAME, "amazon", None, None))
        self.assertEqual(result["version_name"], VERSION_NAME)
        self.assertEqual(result["platform"], "amazon")
        self.assertEqual(result["material_direction"], images.RUG_MATERIAL)
        self.assertEqual(set(result["rules_by_size"]), {"2X3", "2X5", "5X7"})
        self.assertEqual(result["rules_by_size"]["2X3"]["主图片 URL"]["primary"], "封面图2X3门口")

    def test_name_is_a_bound_parameter(self):
        name = "Christmas' OR TRUE --"
        _, cursor = self.load([(1, self.config())], name=name)
        call = next(call for call in cursor.execute.call_args_list if "listing_image_versions" in call.args[0])
        self.assertNotIn(name, call.args[0])
        self.assertEqual(call.args[1][0], name)

    def test_disabled_or_missing_version_is_rejected(self):
        # A disabled row is excluded by SQL and yields an empty result.
        with self.assertRaises(ValueError):
            self.load([])

    def test_duplicate_enabled_versions_are_rejected(self):
        with self.assertRaises(ValueError):
            self.load([(1, self.config()), (1, self.config())])

    def test_bad_schema_and_non_string_names_are_rejected(self):
        with self.assertRaises(ValueError):
            self.load([(99, self.config())])
        config = self.config()
        config["groups"][0]["rules"]["主图片 URL"]["alternatives"] = [123]
        with self.assertRaises(ValueError):
            self.load([(1, config)])

    def test_missing_required_type_is_rejected(self):
        config = self.config()
        del config["groups"][0]["rules"]["主图片 URL"]["type"]
        with self.assertRaises(ValueError):
            self.load([(1, config)])


class ExcelVersionTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.input = self.directory / "source.xlsx"
        self.output = self.directory / "source_尺寸图片已匹配.xlsx"

    def row(self, size="2X3", skc=SKC, material=images.RUG_MATERIAL):
        return {"SKC": skc, "材质方向": material, "size_text": size,
                **{slot: "https://old.test/stale.jpg" for slot in images.IMAGE_COLUMNS}}

    def run_match(self, rows, version=None, frames=None):
        pd.DataFrame(rows).to_excel(self.input, index=False)
        with patch.object(images, "load_image_data_from_pg", return_value=(
            {SKC: image_frame()} if frames is None else frames
        )):
            result = images.match_rug_images(
                self.input, self.output, CONFIG_PATH, image_version=version or version_for()
            )
        return result, pd.read_excel(self.output, keep_default_na=False)

    def test_size_order_prefix_variants_and_normalization(self):
        result, output = self.run_match([self.row("2 × 3 FT"), self.row("5x7")])
        self.assertEqual(result["matched_rows"], 2)
        self.assertEqual(output["主图片 URL"].tolist(), [
            "https://images.test/door.jpg", "https://images.test/living.jpg"
        ])
        self.assertEqual(output["其他图片 URL1"].tolist(), [
            "https://images.test/living.jpg", "https://images.test/door.jpg"
        ])
        self.assertEqual(output["样本图片 URL"].tolist(), ["https://images.test/swatch.jpg"] * 2)
        self.assertTrue((output["其他图片 URL8"] == "").all())
        self.assertEqual(result["missing_image_details"], [])

    def test_parent_and_other_material_rows_are_untouched(self):
        rows = [self.row(skc=""), self.row(size=""),
                self.row(skc="KITCHEN", material="仿羊绒厨房垫"), self.row()]
        result, output = self.run_match(rows)
        self.assertEqual(result["matched_rows"], 1)
        self.assertEqual(output.loc[:2, "主图片 URL"].tolist(), ["https://old.test/stale.jpg"] * 3)
        self.assertEqual(output.at[3, "主图片 URL"], "https://images.test/door.jpg")

    def test_unknown_size_fails_before_writing_result(self):
        pd.DataFrame([self.row(), self.row(size="9X12")]).to_excel(self.input, index=False)
        with patch.object(images, "load_image_data_from_pg", return_value={SKC: image_frame()}):
            with self.assertRaisesRegex(ValueError, "9X12"):
                images.match_rug_images(self.input, self.output, CONFIG_PATH, image_version=version_for())
        self.assertFalse(self.output.exists())

    def test_missing_images_use_version_names_and_clear_stale_values(self):
        rules = rules_for("封面图2X3门口", "封面图8X10大客厅")
        rules["其他图片 URL1"]["alternatives"] = ["8X10大客厅"]
        rules["其他图片 URL2"] = {"primary": "5X7客厅", "alternatives": [], "type": "不写入"}
        result, output = self.run_match([self.row()], version_for({"2X3": rules}))
        self.assertEqual(output.at[0, "其他图片 URL1"], "")
        self.assertEqual(output.at[0, "其他图片 URL2"], "")
        self.assertEqual(len(result["missing_image_details"]), 1)
        detail = result["missing_image_details"][0]
        self.assertEqual(detail["skc"], SKC)
        self.assertEqual(detail["target_column"], "其他图片 URL1")
        self.assertIn("封面图8X10大客厅", detail["required_image"])
        self.assertIn("8X10大客厅", detail["required_image"])

    def test_skc_without_pg_images_clears_links_and_reports_version_names(self):
        result, output = self.run_match([self.row()], frames={})
        self.assertEqual(result["missing_image_skcs"], [SKC])
        self.assertTrue(all(output.at[0, slot] == "" for slot in images.IMAGE_COLUMNS))
        self.assertEqual(len(result["missing_image_details"]), 3)
        names = " ".join(item["required_image"] for item in result["missing_image_details"])
        self.assertIn("封面图2X3门口", names)
        self.assertIn("封面图5X7客厅", names)
        self.assertIn("Swatch", names)

    def test_alternative_filename_can_supply_the_slot(self):
        rules = rules_for("封面图不存在")
        rules["主图片 URL"]["alternatives"] = ["2X3门口"]
        result, output = self.run_match([self.row()], version_for({"2X3": rules}))
        self.assertEqual(output.at[0, "主图片 URL"], "https://images.test/door.jpg")
        self.assertEqual(result["missing_image_details"], [])

    def test_primary_filename_wins_over_historical_source_slot(self):
        rules = rules_for("封面图2X3门口")
        rules["主图片 URL"]["source"] = {
            "material": images.RUG_MATERIAL, "size": "2x3", "slot": "其他图片 URL1",
        }
        result, output = self.run_match(
            [self.row()], version_for({"2X3": rules}), frames={SKC: typed_image_frame()}
        )
        self.assertEqual(output.at[0, "主图片 URL"], "https://images.test/door.jpg")
        self.assertEqual(result["missing_image_details"], [])

    def test_missing_filename_reports_missing_instead_of_using_source_slot(self):
        rules = rules_for("封面图不存在")
        rules["主图片 URL"]["source"] = {
            "material": images.RUG_MATERIAL, "size": "2x3", "slot": "其他图片 URL1",
        }
        result, output = self.run_match(
            [self.row()], version_for({"2X3": rules}), frames={SKC: typed_image_frame()}
        )
        self.assertEqual(output.at[0, "主图片 URL"], "")
        self.assertEqual(len(result["missing_image_details"]), 1)
        self.assertEqual(result["missing_image_details"][0]["target_column"], "主图片 URL")
        self.assertIn("封面图不存在", result["missing_image_details"][0]["required_image"])

    def test_no_version_fails_before_reading_excel_connecting_or_saving(self):
        with patch.object(images.pd, "read_excel") as read, \
             patch.object(images, "load_image_data_from_pg") as load_images, \
             patch.object(images, "load_enabled_image_version") as load_version, \
             patch.object(images.pd.DataFrame, "to_excel") as save:
            with self.assertRaises(ValueError):
                images.match_rug_images(self.input, self.output, CONFIG_PATH)
        read.assert_not_called()
        load_images.assert_not_called()
        load_version.assert_not_called()
        images.psycopg2.connect.assert_not_called()
        save.assert_not_called()
        self.assertFalse(self.output.exists())


class CommandLineVersionTests(OfflineTestCase):
    def test_image_version_is_required(self):
        with patch.object(sys, "argv", ["pg_v2_set_excel_by_skc_size.py", "source.xlsx"]), \
             redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit) as failure:
                images.parse_args()
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("--image-version", errors.getvalue())

    def test_image_version_and_alias_parse(self):
        for flag in ("--image-version", "--version-name"):
            with self.subTest(flag=flag), patch.object(sys, "argv", [
                "pg_v2_set_excel_by_skc_size.py", "source.xlsx", flag, VERSION_NAME,
                "--no-group-notification",
            ]):
                args = images.parse_args()
                self.assertEqual(args.image_version, VERSION_NAME)
                self.assertEqual(args.input_path, Path("source.xlsx"))
                self.assertTrue(args.no_group_notification)

    def test_batch_loads_version_once_and_passes_it_to_each_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = Namespace(input_path=None, output=None, in_place=False,
                             pg_config=CONFIG_PATH, image_version=VERSION_NAME, material_direction=None,
                             missing_image_output=root / "missing.txt",
                             missing_image_details_output=root / "details.txt",
                             no_group_notification=True)
            version = version_for()
            inputs = [root / "one.xlsx", root / "two.xlsx"]
            result = {"output_path": root / "out.xlsx", "processed_skcs": [SKC],
                      "matched_rows": 1, "missing_image_skcs": [], "skipped_skcs": {},
                      "missing_image_details": [{"skc": SKC, "required_image": "Swatch"}]}
            with patch.object(images, "parse_args", return_value=args), \
                 patch.object(images, "discover_input_files", return_value=inputs), \
                 patch.object(images, "load_enabled_image_version", return_value=version) as load, \
                 patch.object(images, "match_rug_images", return_value=result) as match, \
                 patch.object(images, "send_missing_image_notifications") as notify, \
                 redirect_stdout(io.StringIO()):
                images.main()
            load.assert_called_once_with(VERSION_NAME, CONFIG_PATH, None)
            self.assertEqual(match.call_count, 2)
            for call in match.call_args_list:
                self.assertIs(call.kwargs["image_version"], version)
            notify.assert_not_called()
            self.assertIn("Swatch", args.missing_image_details_output.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
