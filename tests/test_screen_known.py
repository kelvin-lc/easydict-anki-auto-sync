import unittest

import screen_known


def note(note_id, word, level='A1', tags=(), cards=None, meaning='意思', audio=''):
    return {'noteId': note_id, 'tags': list(tags), 'cards': cards or [note_id * 10],
            'fields': {'Word': {'value': word}, 'Meaning': {'value': meaning},
                       'Level': {'value': level}, 'Usage': {'value': 'n. ' + level},
                       'Audio': {'value': audio}}}


class BuildItemsTests(unittest.TestCase):
    def test_lists_words_by_level_then_alphabet(self):
        items, hidden = screen_known.build_items(
            [note(1, 'Zoo', 'A1'), note(2, 'bear', 'B1'), note(3, 'apple', 'A1')], set())
        self.assertEqual([(i['level'], i['word']) for i in items],
                         [('A1', 'apple'), ('A1', 'Zoo'), ('B1', 'bear')])
        self.assertEqual(hidden, 0)

    def test_hides_cards_suspended_for_other_reasons_but_keeps_known(self):
        items, hidden = screen_known.build_items(
            [note(1, 'dup', cards=[10]), note(2, 'easy', tags=['known'], cards=[20]), note(3, 'new')], {10, 20})
        self.assertEqual([(i['word'], i['known']) for i in items], [('easy', True), ('new', False)])
        self.assertEqual(hidden, 1)

    def test_fields_become_plain_text_and_audio_names(self):
        [item], _ = screen_known.build_items(
            [note(1, '<b>pig</b>&nbsp;', meaning='n. 猪<br>猪肉', audio='[sound:ox_1.mp3]')], set())
        self.assertEqual((item['word'], item['meaning'], item['audio']), ('pig', 'n. 猪 猪肉', 'ox_1.mp3'))


class ApplyTests(unittest.TestCase):
    def test_marks_known_and_restores_unknown_within_the_deck_only(self):
        calls = []
        def anki(action, **params):
            calls.append((action, params))
            if action == 'findCards':
                return [int(n) * 10 for n in params['query'][4:].split(',')]
        counts = screen_known.apply_changes(anki, known=[1, 2, 99], unknown=[3, 'x'], allowed={1, 2, 3})
        self.assertEqual(counts, (2, 1))
        self.assertEqual(calls, [
            ('addTags', {'notes': [1, 2], 'tags': 'known'}),
            ('findCards', {'query': 'nid:1,2'}),
            ('suspend', {'cards': [10, 20]}),
            ('removeTags', {'notes': [3], 'tags': 'known aural'}),
            ('updateNoteFields', {'note': {'id': 3, 'fields': {'AudioOnly': ''}}}),
            ('findCards', {'query': 'nid:3'}),
            ('unsuspend', {'cards': [30]})])

    def test_nothing_to_apply_makes_no_calls(self):
        calls = []
        self.assertEqual(screen_known.apply_changes(lambda *a, **k: calls.append(a), [], [], {1}), (0, 0))
        self.assertEqual(calls, [])


class ListenTests(unittest.TestCase):
    def test_heard_flag_comes_from_tags(self):
        items, _ = screen_known.build_items([note(1, 'pig', tags=['known', 'Heard']), note(2, 'cow', tags=['known'])], set())
        self.assertEqual([(i['word'], i['heard']) for i in items], [('cow', False), ('pig', True)])

    def test_missed_word_returns_to_study_and_undo_restores_it(self):
        calls = []
        def anki(action, **params):
            calls.append((action, params))
            if action == 'findCards':
                return [50]
        screen_known.mark_heard(anki, 5, heard=False)
        self.assertEqual(calls, [('removeTags', {'notes': [5], 'tags': 'known'}),
                                 ('addTags', {'notes': [5], 'tags': 'aural'}),
                                 ('updateNoteFields', {'note': {'id': 5, 'fields': {'AudioOnly': '1'}}}),
                                 ('findCards', {'query': 'nid:5'}),
                                 ('unsuspend', {'cards': [50]})])
        calls.clear()
        screen_known.mark_heard(anki, 5, heard=False, undo=True)
        self.assertEqual(calls, [('removeTags', {'notes': [5], 'tags': 'aural'}),
                                 ('addTags', {'notes': [5], 'tags': 'known'}),
                                 ('updateNoteFields', {'note': {'id': 5, 'fields': {'AudioOnly': ''}}}),
                                 ('findCards', {'query': 'nid:5'}),
                                 ('suspend', {'cards': [50]})])

    def test_heard_word_is_tagged_and_undo_untags(self):
        calls = []
        screen_known.mark_heard(lambda action, **params: calls.append((action, params)), 5, heard=True)
        screen_known.mark_heard(lambda action, **params: calls.append((action, params)), 5, heard=True, undo=True)
        self.assertEqual(calls, [('addTags', {'notes': [5], 'tags': 'heard'}),
                                 ('removeTags', {'notes': [5], 'tags': 'heard'})])


if __name__ == '__main__':
    unittest.main()
