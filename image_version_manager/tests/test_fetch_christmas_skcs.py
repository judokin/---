"""No live Feishu writes, notifications, or SKCS.txt changes."""
import unittest
from argparse import Namespace
from unittest.mock import MagicMock, patch

import pandas as pd
import fetch_skcs_by_material as fetch
import pg_set_excel_by_skc_size as images


class ChristmasTests(unittest.TestCase):
    def test_view_filter_and_no_notifications(self):
        args = Namespace(material_direction='印花地毯圣诞专用', check_images=True, no_group_notification=True)
        with patch.object(fetch, 'parse_args', return_value=args), \
             patch.object(fetch, 'get_tenant_access_token', return_value='test-token'), \
             patch.object(fetch, 'fetch_skcs', return_value=['complete', 'missing']) as read, \
             patch.object(fetch, 'check_images', return_value={'missing_image_details': [('missing', 'SWATCH')]}) as check, \
             patch.object(fetch, 'write_skcs') as write, \
             patch.object(fetch, 'send_notifications') as notify:
            fetch.main()
            self.assertEqual(read.call_args.args[2], 'vewJPF7bhh')
            check.assert_called_once_with(args.material_direction, ['complete', 'missing'], notify=False)
            write.assert_called_once_with(['complete'])
            notify.assert_not_called()

    def test_custom_rules_accept_prefix_variants_and_exclude_missing_images(self):
        rules = {slot: {'primary': '留空', 'alternatives': [], 'type': '不写入'} for slot in images.IMAGE_COLUMNS}
        rules['主图片 URL'] = {'primary': '封面图5X7客厅', 'alternatives': ['5X7客厅'], 'type': '优先匹配'}
        rules['样本图片 URL'] = {'primary': 'SWATCH', 'alternatives': [], 'type': '优先匹配'}
        config = {'groups': [{'sizes': [size], 'rules': rules} for size in ['5X7', '6X9']]}
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value.fetchall.return_value = [(1, config)]
        frames = {
            'complete': pd.DataFrame([{'文件名': 'ABC-5×7 客厅.jpg', '图片地址': 'https://test/1'},
                                      {'文件名': 'ABC-Swatch.jpg', '图片地址': 'https://test/2'}]),
            'missing': pd.DataFrame([{'文件名': 'ABC-封面图5x7客厅.jpg', '图片地址': 'https://test/3'}]),
        }
        with patch.object(images, 'load_pg_config', return_value={}), \
             patch.object(images.psycopg2, 'connect', return_value=connection), \
             patch.object(images, 'load_image_data_from_pg', return_value=frames):
            result = images.check_skc_image_completeness(['complete', 'missing', 'absent'], '印花地毯圣诞专用')
        self.assertEqual(result['checked_sizes'], ['5X7', '6X9'])
        self.assertEqual(result['missing_image_skcs'], ['absent'])
        self.assertEqual(result['missing_image_details'], [
            ('missing', 'SWATCH'), ('absent', '封面图5X7客厅 或 5X7客厅'), ('absent', 'SWATCH')])


if __name__ == '__main__':
    unittest.main()
