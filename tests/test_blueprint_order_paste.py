import os
import unittest
from copy import deepcopy
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from tests.test_blueprint_multi_drag import make_window

class BlueprintOrderPasteTests(unittest.TestCase):
    def setUp(self):
        self.window = make_window()
    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
    def copy_nodes(self, *indices):
        self.window.scene.clearSelection()
        for index in indices:
            self.window._node_items[index].setSelected(True)
        self.window.copy_selected()
    def test_paste_root_clears_source_group(self):
        w = self.window
        w.enter_group('g1')
        self.copy_nodes(0, 1)
        w.focus_root()
        w.paste_tasks()
        self.assertEqual([t['description'] for t in w.tasks[4:]], ['A 副本', 'B 副本'])
        self.assertTrue(all('group_id' not in t and 'group_name' not in t for t in w.tasks[4:]))
        w.undo()
        self.assertEqual(len(w.tasks), 4)
        w.redo()
        self.assertEqual(len(w.tasks), 6)
    def test_paste_into_another_group_and_remap_links(self):
        w = self.window
        w.tasks[0]['flow_next'] = 'B'
        w.tasks[0]['condition_true_jump_to'] = 2
        w.tasks[1]['condition_false_jump_to'] = 3
        w.refresh()
        self.copy_nodes(1, 0)
        w.enter_group('g2')
        w.paste_tasks()
        a, b = w.tasks[4:]
        self.assertEqual(a['flow_next'], b['id'])
        self.assertEqual(a['condition_true_jump_to'], 6)
        self.assertNotIn('condition_false_jump_to', b)
        self.assertEqual([a['group_id'], b['group_id']], ['g2', 'g2'])
    def test_group_order_moves_tasks_and_jumps(self):
        w = self.window
        w.tasks[0]['condition_true_jump_to'] = 3
        w.move_group_execution('g2', -1)
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'A', 'B'])
        self.assertEqual(w.tasks[2]['condition_true_jump_to'], 1)
        self.assertEqual(w.group_metadata['order'], ['g2', 'g1'])
        w.apply_blueprint()
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'A', 'B'])
        w.undo()
        self.assertEqual([t['id'] for t in w.tasks], ['A', 'B', 'C', 'D'])
        w.redo()
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'A', 'B'])
    def test_cross_group_flow_requires_explicit_edit(self):
        w = self.window
        w.tasks[1]['flow_next'] = 'C'
        with patch('blueprint_groups.QMessageBox.warning') as warning:
            w.move_group_execution('g2', -1)
        warning.assert_called_once()
        self.assertEqual([t['id'] for t in w.tasks], ['A', 'B', 'C', 'D'])
    def test_nested_group_moves_with_parent(self):
        w = self.window
        w.group_metadata['names']['child'] = '子组'
        w.group_metadata['parents']['child'] = 'g1'
        w.group_metadata['children']['g1'] = ['child']
        w.group_metadata['children']['child'] = []
        w.tasks[1]['group_id'] = 'child'
        w.move_group_execution('g1', 1)
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'A', 'B'])
        self.assertEqual(w.tasks[3]['group_id'], 'child')

    def test_group_order_preserves_internal_flow_and_saved_positions(self):
        w = self.window
        w.tasks[0]['flow_next'] = 'B'
        w.tasks[2]['flow_next'] = 'D'
        w.tasks[0]['loop_target'] = 4
        w.tasks[2]['switch_cases'] = {'done': 2}
        old_positions = deepcopy(w.layout_data['positions'])
        saved = []
        w.save_callback = lambda *args: saved.append(deepcopy(args))
        w.move_group_execution('g2', -1)
        w.apply_blueprint()
        tasks, layout, metadata = saved[-1]
        self.assertEqual([t['id'] for t in tasks], ['C', 'D', 'A', 'B'])
        self.assertEqual(tasks[0]['flow_next'], 'D')
        self.assertEqual(tasks[2]['flow_next'], 'B')
        self.assertEqual(tasks[2]['loop_target'], 2)
        self.assertEqual(tasks[0]['switch_cases'], {'done': 4})
        self.assertEqual(tuple(layout['positions']['0']), tuple(old_positions['2']))
        self.assertEqual(metadata['order'], ['g2', 'g1'])
        reopened = type(w)(tasks, layout, lambda *args: None, metadata, None, {})
        try:
            self.assertEqual([t['id'] for t in reopened.tasks], ['C', 'D', 'A', 'B'])
        finally:
            reopened.close()
            reopened.deleteLater()

    def test_paste_to_nested_group_uses_current_focus(self):
        w = self.window
        self.copy_nodes(0)
        w.group_metadata['names']['child'] = '子组'
        w.group_metadata['parents']['child'] = 'g2'
        w.group_metadata['children']['g2'] = ['child']
        w.group_metadata['children']['child'] = []
        w.enter_group('child')
        w.paste_tasks()
        self.assertEqual(w.tasks[-1]['group_id'], 'child')
        self.assertEqual(w.tasks[-1]['group_name'], '子组')

    def test_noncontiguous_group_is_not_partially_reordered(self):
        w = self.window
        w.tasks[1]['group_id'] = 'g2'
        w.tasks[2]['group_id'] = 'g1'
        with patch('blueprint_groups.QMessageBox.warning') as warning:
            w.move_group_execution('g2', -1)
        warning.assert_called_once()
        self.assertEqual(w.group_metadata['order'], ['g1', 'g2'])
        self.assertEqual(len(w.history), 0)

    def test_swapped_group_starts_remain_connected_across_intervening_step(self):
        w = self.window
        separator = {'id': 'X', 'type': 'delay', 'description': '未分组步骤', 'enabled': True}
        w.tasks.insert(2, separator)
        w.layout_data['positions']['4'] = [400, 800]
        w.refresh()
        w.move_group_execution('g2', -1)
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'X', 'A', 'B'])
        connections = {(source, target, is_default)
                       for source, output, target, is_default in w._connections()
                       if output == 'output'}
        # 普通输出通过列表顺序连接，不写显式边，以免 apply_blueprint 回排。
        self.assertIn((1, 2, True), connections)
        self.assertIn((2, 3, True), connections)
        self.assertIsNone(w.tasks[1].get('flow_next'))
        w.apply_blueprint()
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'X', 'A', 'B'])

    def test_three_groups_keep_swapped_order_after_apply(self):
        w = self.window
        w.tasks.extend([{'id': str(i), 'type': 'normal', 'description': str(i), 'enabled': True,
                         'group_id': gid, 'group_name': gid}
                        for gid, numbers in [('g2', (5, 6)), ('g3', (7, 8, 9))]
                        for i in numbers])
        # Fixture originally has two two-step groups. Normalize them to 1..9, three steps per group.
        for index, number in enumerate(range(1, 10)):
            w.tasks[index]['id'] = str(number)
            w.tasks[index]['description'] = str(number)
            w.tasks[index]['group_id'] = 'g1' if number <= 3 else 'g2' if number <= 6 else 'g3'
        w.group_metadata['names']['g3'] = '组三'
        w.group_metadata['parents']['g3'] = None
        w.group_metadata['children']['g3'] = []
        w.group_metadata['order'] = ['g1', 'g2', 'g3']
        w.layout_data['positions'] = {str(i): [i * 100, 100] for i in range(9)}
        w.move_group_execution('g3', -1)
        self.assertEqual([t['id'] for t in w.tasks], ['1', '2', '3', '7', '8', '9', '4', '5', '6'])
        w.apply_blueprint()
        self.assertEqual([t['id'] for t in w.tasks], ['1', '2', '3', '7', '8', '9', '4', '5', '6'])
        self.assertEqual(w._connections(), [(i, 'output', i + 1, True) for i in range(8)])

    def test_apply_keeps_mixed_default_and_explicit_chain(self):
        w = self.window
        # A -> B is default, B -> C explicit, C -> D default.
        # Previously apply visited A, B, C then incorrectly moved D independently
        # whenever other starts were interleaved with this chain.
        w.tasks[1]['flow_next'] = 'C'
        before = [t['id'] for t in w.tasks]
        w.apply_blueprint()
        self.assertEqual([t['id'] for t in w.tasks], before)
        self.assertEqual([(s, t) for s, output, t, default in w._connections()
                          if output == 'output'], [(0, 1), (1, 2), (2, 3)])

    def test_apply_after_swap_with_internal_explicit_edges(self):
        w = self.window
        w.tasks[0]['flow_next'] = 'B'
        w.tasks[2]['flow_next'] = 'D'
        w.move_group_execution('g2', -1)
        w.apply_blueprint()
        self.assertEqual([t['id'] for t in w.tasks], ['C', 'D', 'A', 'B'])
        self.assertEqual([(s, t) for s, output, t, default in w._connections()
                          if output == 'output'], [(0, 1), (1, 2), (2, 3)])

    def test_user_three_group_mixed_connection_reproduction(self):
        w = self.window
        w.tasks[:] = [dict(id=str(i), description=str(i), type='normal', enabled=True,
                          group_id=f'g{(i - 1) // 3 + 1}') for i in range(1, 10)]
        w.group_metadata['names']['g3'] = '组三'
        w.group_metadata['parents']['g3'] = None
        w.group_metadata['children']['g3'] = []
        w.group_metadata['order'] = ['g1', 'g3', 'g2']
        w.tasks[2]['flow_next'] = '7'
        w.tasks[5]['flow_next_disabled'] = True
        w.tasks[8]['flow_next'] = '4'
        w.collapsed_groups = {'g1', 'g2', 'g3'}
        w.refresh()
        w.apply_blueprint()
        self.assertEqual([t['id'] for t in w.tasks], list('123789456'))
        w.enter_group('g3')
        self.assertEqual([(edge['source'].task['id'], edge['target'].task['id'])
                          for edge in w._edges if edge['output'] == 'output'], [('7', '8'), ('8', '9')])
        w.enter_group('g2')
        self.assertEqual([(edge['source'].task['id'], edge['target'].task['id'])
                          for edge in w._edges if edge['output'] == 'output'], [('4', '5'), ('5', '6')])

if __name__ == '__main__':
    unittest.main()
