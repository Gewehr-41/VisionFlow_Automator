import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import unittest
from pathlib import Path
from copy import deepcopy
from unittest.mock import patch, Mock
from types import SimpleNamespace
from contextlib import ExitStack
import json
import zipfile
import tasks
from preset_manager import PresetManagerMixin

from template_assets import delete_templates, rename_template, rename_references, template_path
from template_assets import import_templates, export_templates
import workspace_ui as ui
import main
import config
import numpy as np
from PySide6.QtWidgets import (QApplication, QPushButton, QListWidget, QAbstractItemView,
                              QComboBox, QTreeWidget, QTreeWidgetItem, QLineEdit)

_APP = QApplication.instance() or QApplication([])

class TemplateAssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        (self.folder / 'old.png').write_bytes(b'original')
    def tearDown(self):
        self.temp.cleanup()

    def test_zip_import_nested_images_and_collisions_without_path_extraction(self):
        image = ui.QPixmap(12, 8)
        image.fill(ui.Qt.red)
        source = self.folder / 'source.png'
        image.save(str(source))
        archive = self.folder / 'images.zip'
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('../old.png', source.read_bytes())
            package.writestr('nested/old.png', source.read_bytes())
            package.writestr('nested/readme.txt', b'ignore')
            package.writestr('broken.png', b'bad image')
        imported, failures = import_templates(self.folder, [archive])
        self.assertEqual(imported, ['old_2', 'old_3'])
        self.assertEqual(len(failures), 1)
        self.assertEqual((self.folder / 'old.png').read_bytes(), b'original')
        self.assertFalse((self.folder / 'nested').exists())
        self.assertFalse(ui.QPixmap(str(self.folder / 'old_2.png')).isNull())

    def test_export_zip_roundtrip_and_original_names(self):
        source = self.folder / '测试.png'
        image = ui.QPixmap(12, 8)
        image.fill(ui.Qt.green)
        image.save(str(source))
        destination = self.folder / 'export.zip'
        export_templates(self.folder, ['测试', '测试'], destination)
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(archive.namelist(), ['测试.png'])
            self.assertEqual(archive.read('测试.png'), source.read_bytes())
        imported, failures = import_templates(self.folder / 'imported', [destination])
        self.assertEqual(imported, ['测试'])
        self.assertEqual(failures, [])

    def test_invalid_archive_and_empty_archive_are_reported(self):
        invalid = self.folder / 'invalid.zip'
        invalid.write_bytes(b'bad zip')
        empty = self.folder / 'empty.zip'
        with zipfile.ZipFile(empty, 'w'):
            pass
        imported, failures = import_templates(self.folder, [invalid, empty])
        self.assertEqual(imported, [])
        self.assertEqual(len(failures), 2)

    def test_failed_zip_export_keeps_existing_file(self):
        destination = self.folder / 'export.zip'
        destination.write_bytes(b'original archive')
        with patch.object(zipfile.ZipFile, 'write', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                export_templates(self.folder, ['old'], destination)
        self.assertEqual(destination.read_bytes(), b'original archive')
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ['export.zip', 'old.png'])
    def test_rename_nested_references_preserves_unrelated_text(self):
        data = {'template': 'old', 'templates': ['old', 'other'], 'description': 'old',
                'detour_steps': [{'next_template': 'old', 'condition_templates': ' old，other'}],
                'event': {'type': 'event', 'key': 'old', 'event_template': 'old'},
                'stage_templates': ['old'], 'back_to_menu_template': 'old'}
        persist = []
        rename_template(self.folder, 'old', '新名称', [data, data], lambda: persist.append(deepcopy(data)))
        self.assertFalse((self.folder / 'old.png').exists())
        self.assertEqual((self.folder / '新名称.png').read_bytes(), b'original')
        self.assertEqual(data['template'], '新名称')
        self.assertEqual(data['templates'], ['新名称', 'other'])
        self.assertEqual(data['detour_steps'][0]['condition_templates'], ' 新名称，other')
        self.assertEqual(data['event']['key'], '新名称')
        self.assertEqual(data['description'], 'old')
        self.assertEqual(len(persist), 1)
    def test_conflict_never_overwrites(self):
        (self.folder / 'New.png').write_bytes(b'other')
        with self.assertRaises(ValueError):
            rename_template(self.folder, 'old', 'new', [], lambda: None)
        self.assertEqual((self.folder / 'New.png').read_bytes(), b'other')
    def test_invalid_names(self):
        for name in ('', '../bad', 'a/b', 'a,b', 'bad.', ' a', 'NUL', 'COM1', 'bad:'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                template_path(self.folder, name)
    def test_failed_save_rolls_back_file_and_memory(self):
        data = [{'template': 'old'}]
        def fail():
            raise OSError('save failed')
        with self.assertRaises(OSError):
            rename_template(self.folder, 'old', 'new', [data], fail)
        self.assertEqual(data, [{'template': 'old'}])
        self.assertTrue((self.folder / 'old.png').exists())
        self.assertFalse((self.folder / 'new.png').exists())
    def test_batch_delete_permanently_removes_files_without_backup(self):
        (self.folder / 'second.png').write_bytes(b'second')
        delete_templates(self.folder, ['old', 'second'])
        self.assertFalse((self.folder / 'old.png').exists())
        self.assertFalse((self.folder / 'second.png').exists())
        self.assertEqual(list(self.folder.iterdir()), [])
    def test_batch_delete_prevalidates_all_files(self):
        with self.assertRaises(FileNotFoundError):
            delete_templates(self.folder, ['old', 'missing'])
        self.assertTrue((self.folder / 'old.png').exists())
    def test_delete_failure_reports_partial_deletion_and_continues(self):
        (self.folder / 'second.png').write_bytes(b'second')
        (self.folder / 'third.png').write_bytes(b'third')
        original = Path.unlink
        def fail(path, *args, **kwargs):
            if path.name == 'second.png' and path.parent == self.folder:
                raise PermissionError('locked')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'unlink', fail), self.assertRaisesRegex(OSError, '已删除 2 个模板'):
            delete_templates(self.folder, ['old', 'second', 'third'])
        self.assertFalse((self.folder / 'old.png').exists())
        self.assertFalse((self.folder / 'third.png').exists())
        self.assertTrue((self.folder / 'second.png').exists())
        self.assertFalse((self.folder / '.deleted_templates').exists())

class TemplateLibraryTests(unittest.TestCase):
    def test_library_multiselect_exports_zip_by_default(self):
        host = ui.QWidget()
        host.mode_tasks = {}
        def run_dialog(dialog):
            rows = dialog.findChild(QListWidget)
            rows.item(0).setSelected(True)
            rows.item(1).setSelected(True)
            export = next(b for b in dialog.findChildren(QPushButton) if b.text() == '导出')
            self.assertTrue(export.isEnabled())
            export.click()
            return 0
        try:
            with patch.object(main, 'templates', {n: np.zeros((10, 10, 3), np.uint8) for n in ('a', 'b')}), \
                 patch.object(ui.QDialog, 'exec', run_dialog), \
                 patch.object(ui.QFileDialog, 'getSaveFileName', return_value=('output', 'ZIP 压缩包 (*.zip)')) as save, \
                 patch('template_assets.export_templates') as export:
                ui.library(host)
                self.assertTrue(save.call_args.args[2].endswith('.zip'))
                export.assert_called_once_with(config.ICON_DIR, ['a', 'b'], 'output.zip')
        finally:
            host.deleteLater()

    def test_library_import_dialog_accepts_zip(self):
        host = ui.QWidget()
        host.mode_tasks = {}
        def run_dialog(dialog):
            next(b for b in dialog.findChildren(QPushButton) if b.text() == '导入').click()
            return 0
        try:
            with patch.object(main, 'templates', {}), \
                 patch.object(main, 'reload_templates'), \
                 patch.object(ui.QDialog, 'exec', run_dialog), \
                 patch.object(ui.QFileDialog, 'getOpenFileNames', return_value=(['images.zip'], '')) as choose, \
                 patch('template_assets.import_templates', return_value=([], [])) as load:
                ui.library(host)
                self.assertIn('*.zip', choose.call_args.args[3])
                load.assert_called_once_with(config.ICON_DIR, ['images.zip'])
        finally:
            host.deleteLater()

    def test_rename_persists_all_sources_and_preserves_editor_draft(self):
        self.check_rename_integration(False)

    def test_rename_save_failure_restores_all_files_and_live_data(self):
        self.check_rename_integration(True)

    def check_rename_integration(self, fail):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            directory = Path(folder)
            (directory / 'old.png').write_bytes(b'png')
            files = []
            for attr in ('TASKS_FILE', 'PRESETS_FILE', 'BLUEPRINT_GRAPH_FILE'):
                file = directory / (attr + '.json')
                file.write_bytes(b'{}')
                files.append(file)
                stack.enter_context(patch.object(tasks, attr, str(file)))
            for attr, value in {
                'TASKS': [{'type': 'normal', 'template': 'old'}],
                'TASK_PRESETS': {}, 'USER_PRESETS': {}, 'SNIPPETS': {}, 'FALLBACK_STEPS': {}
            }.items():
                stack.enter_context(patch.object(tasks, attr, value))
            stack.enter_context(patch.object(config, 'ICON_DIR', folder))
            reload = stack.enter_context(patch.object(main, 'reload_templates'))
            host = ui.QWidget()
            host.mode_combo = QComboBox(host)
            host.mode_combo.addItem('preset')
            host.mode_tasks = {'custom': [{'template': 'old'}], 'preset': deepcopy(tasks.TASKS)}
            host.mode_group_metadata = {}
            host.deleted_preset_names = set()
            host.mode_fallback_steps = {'preset': [{'template': 'old'}]}
            host.snippets = {'part': [{'template': 'old'}]}
            host.blueprint_graphs = {'preset': {'tasks': [{'template': 'old'}]}}
            host.task_clipboard = {'tasks': [{'template': 'old'}]}
            host.blueprint_window = SimpleNamespace(
                tasks=[{'template': 'old'}], history=[{'tasks': [{'template': 'old'}]}],
                redo_history=[{'tasks': [{'next_template': 'old'}]}],
                clipboard=[{'template': 'old'}], scene=Mock(), template_edit=QLineEdit('old', host))
            host.template_edit = QLineEdit('old', host)
            host.threshold_edit = QLineEdit('.777', host)
            host.task_list = QTreeWidget(host)
            item = QTreeWidgetItem(['step'])
            item.setData(0, ui.Qt.UserRole + 1, 0)
            host.task_list.addTopLevelItem(item)
            ui.describe_step(host, item, tasks.TASKS[0])
            host._save_presets = lambda: PresetManagerMixin._save_presets(host)
            if fail:
                stack.enter_context(patch.object(tasks, 'save_blueprint_graphs', side_effect=OSError('disk full')))
            try:
                if fail:
                    with self.assertRaises(OSError):
                        ui.rename_library_template(host, 'old', 'new')
                    self.assertTrue((directory / 'old.png').exists())
                    self.assertFalse((directory / 'new.png').exists())
                    self.assertTrue(all(f.read_bytes() == b'{}' for f in files))
                    self.assertEqual(tasks.TASKS[0]['template'], 'old')
                    self.assertEqual(host.mode_tasks['preset'][0]['template'], 'old')
                    self.assertEqual(host.task_clipboard['tasks'][0]['template'], 'old')
                    self.assertEqual(host.blueprint_window.tasks[0]['template'], 'old')
                    self.assertEqual(host.template_edit.text(), 'old')
                    reload.assert_not_called()
                else:
                    ui.rename_library_template(host, 'old', 'new')
                    saved_tasks, saved_presets, saved_graphs = [json.loads(f.read_text('utf-8')) for f in files]
                    self.assertEqual(saved_tasks[0]['template'], 'new')
                    self.assertEqual(saved_presets['preset'][0]['template'], 'new')
                    self.assertEqual(saved_presets['__fallback__']['preset'][0]['template'], 'new')
                    self.assertEqual(saved_presets['__snippets__']['part'][0]['template'], 'new')
                    self.assertEqual(saved_graphs['preset']['tasks'][0]['template'], 'new')
                    self.assertEqual(host.task_clipboard['tasks'][0]['template'], 'new')
                    bp = host.blueprint_window
                    self.assertEqual(bp.tasks[0]['template'], 'new')
                    self.assertEqual(bp.history[0]['tasks'][0]['template'], 'new')
                    self.assertEqual(bp.redo_history[0]['tasks'][0]['next_template'], 'new')
                    self.assertEqual(bp.clipboard[0]['template'], 'new')
                    self.assertEqual(bp.template_edit.text(), 'new')
                    self.assertEqual(host.template_edit.text(), 'new')
                    self.assertIn('new', item.toolTip(0))
                    reload.assert_called_once()
                self.assertEqual(host.threshold_edit.text(), '.777')
            finally:
                host.deleteLater()

    def test_reference_scan_covers_legacy_events(self):
        host = SimpleNamespace(mode_tasks={'preset': [{'type': 'event', 'key': 'old'}]})
        self.assertIn('old', ui.references(host))

    def test_library_rename_action_selects_new_name(self):
        host = ui.QWidget()
        host.mode_tasks = {}
        image = np.zeros((10, 10, 3), np.uint8)
        def rename(editor, old, new):
            self.assertIs(editor, host)
            self.assertEqual((old, new), ('old', '新模板'))
            main.templates = {'新模板': image}
        def run_dialog(dialog):
            rows = dialog.findChild(QListWidget)
            rows.setCurrentRow(0)
            next(b for b in dialog.findChildren(QPushButton) if b.text() == '重命名').click()
            self.assertEqual(rows.currentItem().data(ui.Qt.UserRole), '新模板')
            return 0
        try:
            with patch.object(main, 'templates', {'old': image}), \
                 patch.object(ui, 'rename_library_template', side_effect=rename) as rename_mock, \
                 patch.object(ui.QInputDialog, 'getText', return_value=('新模板', True)), \
                 patch.object(ui.QDialog, 'exec', run_dialog):
                ui.library(host)
                rename_mock.assert_called_once()
        finally:
            host.deleteLater()

    def test_reference_scan_covers_nested_fallback_snippets_and_blueprint(self):
        host = SimpleNamespace(mode_tasks={'preset': [{'detour_steps': [{'template': 'nested'}]}]},
                               mode_fallback_steps={'preset': [{'event_template': 'fallback'}]},
                               snippets={'part': {'tasks': [{'condition_templates': ['part']}]}},
                               blueprint_window=SimpleNamespace(tasks=[{'stage_templates': ['blueprint']}]))
        refs = ui.references(host)
        self.assertEqual(set(refs), {'nested', 'fallback', 'part', 'blueprint'})
    def test_library_multiselect_delete_and_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ('a', 'b'):
                (Path(folder) / (name + '.png')).write_bytes(b'png')
            host = ui.QWidget()
            host.mode_tasks = {}
            host._capture_current_task = lambda: None
            host._capture_task_list = lambda: []
            def run_dialog(dialog):
                rows = dialog.findChild(QListWidget)
                self.assertEqual(rows.selectionMode(), QAbstractItemView.ExtendedSelection)
                rows.item(0).setSelected(True)
                rows.item(1).setSelected(True)
                buttons = dialog.findChildren(QPushButton)
                rename = next(b for b in buttons if b.text() == '重命名')
                delete = next(b for b in buttons if b.text().startswith('删除所选'))
                self.assertFalse(rename.isEnabled())
                self.assertTrue(delete.isEnabled())
                delete.click()
                self.assertEqual(rows.count(), 0)
                return 0
            images = {n: np.zeros((10, 10, 3), np.uint8) for n in ('a', 'b')}
            def reload():
                main.templates = {n: img for n, img in main.templates.items() if (Path(folder) / (n+'.png')).exists()}
            try:
                with patch.object(config, 'ICON_DIR', folder), patch.object(main, 'templates', images), \
                     patch.object(main, 'reload_templates', side_effect=reload), \
                     patch.object(ui.QDialog, 'exec', run_dialog), \
                     patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.Yes) as confirm:
                    ui.library(host)
                    confirm.assert_called_once()
                self.assertEqual(list(Path(folder).iterdir()), [])
            finally:
                host.deleteLater()
    def test_cancel_delete_leaves_library_untouched(self):
        host = ui.QWidget()
        host.mode_tasks = {}
        host._capture_current_task = lambda: None
        def run_dialog(dialog):
            rows = dialog.findChild(QListWidget)
            rows.item(0).setSelected(True)
            next(b for b in dialog.findChildren(QPushButton) if b.text().startswith('删除所选')).click()
            self.assertEqual(rows.count(), 1)
            return 0
        try:
            with patch.object(main, 'templates', {'a': np.zeros((10, 10, 3), np.uint8)}), \
                 patch.object(ui.QDialog, 'exec', run_dialog), \
                 patch.object(ui.QMessageBox, 'question', return_value=ui.QMessageBox.No), \
                 patch('template_assets.delete_templates') as delete:
                ui.library(host)
                delete.assert_not_called()
        finally:
            host.deleteLater()

if __name__ == '__main__':
    unittest.main()
