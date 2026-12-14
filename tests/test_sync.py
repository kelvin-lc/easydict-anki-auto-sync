import io
import pathlib
import plistlib
import subprocess
import urllib.error
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import sync


class SyncTests(unittest.TestCase):
    def test_collect_filters_and_deduplicates_history(self):
        with tempfile.TemporaryDirectory() as directory:
            db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
            records = [
                {'queryText': 'Gas', 'queryFromLanguage': 'English', 'translatedResult': '气体'},
                {'queryText': 'gas', 'queryFromLanguage': 'English', 'translatedResult': '气体'},
                {'queryText': 'participant User as', 'queryFromLanguage': 'English', 'translatedResult': '参加'},
                {'queryText': 'bonjour', 'queryFromLanguage': 'French', 'translatedResult': '你好'},
            ]
            sync.collect(db, records, 100)
            self.assertEqual(db.execute('SELECT word,meaning FROM words').fetchall(), [('gas', '气体')])

    @patch.object(sync, 'RANKS', {})
    def test_audio_retries_then_attaches_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory)
            db = sync.connect(path / 'queue.sqlite3')
            db.execute('INSERT INTO words(word,meaning,seen,note_id) VALUES (?,?,?,?)',
                       ('gas', '气体', 1, 123))
            db.commit()
            calls = []

            def anki(action, **params):
                calls.append((action, params))
                if action == 'notesInfo':
                    return [{'fields': {'Audio': {'value': ''}}}]
                if action == 'storeMediaFile':
                    return params['filename']

            def fail(_word):
                raise RuntimeError('temporary audio failure')

            sync.attach_audio(db, 100, anki, fail)
            self.assertEqual(db.execute('SELECT audio_done,audio_retry_at FROM words').fetchone(),
                             (0, 3700))
            sync.attach_audio(db, 3701, anki, lambda _word: path / 'gas.mp3')
            self.assertEqual(db.execute('SELECT audio_done FROM words').fetchone(), (1,))
            self.assertIn(('updateNoteFields', {'note': {'id': 123,
                'fields': {'Audio': '[sound:gas.mp3]'}}}), calls)
            count = len(calls)
            sync.attach_audio(db, 4000, anki, fail)
            self.assertEqual(len(calls), count)

    def test_existing_queue_migrates_without_losing_cards(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'queue.sqlite3'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE words(word TEXT PRIMARY KEY, meaning TEXT NOT NULL, seen REAL NOT NULL, note_id INTEGER)')
            db.execute('INSERT INTO words VALUES (?,?,?,?)', ('gas', '气体', 1, 123))
            db.commit()
            db.close()
            migrated = sync.connect(path)
            self.assertEqual(migrated.execute('SELECT word,note_id,audio_done FROM words').fetchone(),
                             ('gas', 123, 0))
            migrated.execute("UPDATE words SET enriched=1, rich_json='{}'")
            migrated.commit()
            migrated.close()
            # The one-time refetch for the word family does not repeat.
            self.assertEqual(sync.connect(path).execute('SELECT enriched FROM words').fetchone(), (1,))


class BacklogTests(unittest.TestCase):
    def test_one_scan_finishes_more_than_three_queued_notes(self):
        with tempfile.TemporaryDirectory() as directory:
            db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
            for i in range(7):
                db.execute('INSERT INTO words(word,meaning,seen,note_id) VALUES (?,?,?,?)',
                           ('word'+str(i), '释义', 1, 100+i))
            db.commit()
            def anki(action, **params):
                if action == 'getActiveProfile': return sync.PROFILE
                if action == 'modelNames': return [sync.MODEL]
                if action == 'modelFieldNames': return sync.RICH_FIELDS
            def batch(db, now, call, **kwargs):
                db.execute('UPDATE words SET audio_done=1,enriched=1 WHERE note_id IN (SELECT note_id FROM words WHERE enriched=0 LIMIT 3)')
                db.commit()
            with patch.object(sync, 'attach_audio', side_effect=batch), patch.object(sync, 'enrich'):
                sync.sync(db, 100, anki, config=lambda: None)
            self.assertEqual(db.execute('SELECT count(*) FROM words WHERE enriched=0 OR audio_done=0').fetchone()[0], 0)

    def test_anki_disconnect_does_not_delay_work_for_an_hour(self):
        with tempfile.TemporaryDirectory() as directory:
            db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
            db.execute('INSERT INTO words(word,meaning,seen,note_id) VALUES (?,?,?,?)',
                       ('gas', '气体', 1, 123))
            db.commit()
            def offline(action, **params):
                raise sync.AnkiUnavailable('connection refused')
            for operation in (sync.attach_audio, sync.enrich):
                with self.assertRaises(sync.AnkiUnavailable):
                    operation(db, 100, offline)
            with self.assertRaises(sync.AnkiUnavailable):
                sync.memorize(db, 100, {}, offline)
            self.assertEqual(db.execute('SELECT enriched,audio_done,retry_at,audio_retry_at FROM words').fetchone(),
                             (0, 0, 0, 0))

def queue(directory, *rows):
    db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
    db.executemany('INSERT INTO words(word,meaning,seen,note_id,enriched,audio_done) VALUES (?,?,1,?,1,1)', rows)
    db.commit()
    return db


class MemoryTests(unittest.TestCase):
    def test_parse_memory_cleans_model_output(self):
        content = '<think>x</think>```json\n{"lemma": "Reserve", "roots": "re-(回) + serve(保存)", "mnemonic": "' + '长' * 80 + '", "extra": 1}\n```'
        fields = sync.parse_memory(content, 'reserving')
        self.assertEqual(fields['lemma'], 'reserve')
        self.assertEqual(fields['Roots'], 're-(回) + serve(保存)')
        self.assertEqual(len(fields['Mnemonic']), 45)
        self.assertEqual(sync.parse_memory('{"lemma": "a b", "roots": "<b>"}', 'ab')['lemma'], 'ab')
        self.assertEqual(sync.parse_memory('{"roots": "<b>"}', 'ab')['Roots'], '&lt;b&gt;')
        with self.assertRaises(ValueError):
            sync.parse_memory('not json', 'ab')

    def test_memorize_writes_hints_or_retries_later(self):
        with tempfile.TemporaryDirectory() as directory:
            db = queue(directory, ('deck', '甲板', 7))
            calls = []
            def anki(action, **params):
                calls.append((action, params))
                if action == 'notesInfo':
                    return [{'fields': {'Word': {'value': 'deck'}}}]
            def fail(*_args):
                raise RuntimeError('timeout')
            sync.memorize(db, 100, {}, anki, fail)
            self.assertEqual(db.execute('SELECT llm_done,llm_retry_at FROM words').fetchone(), (0, 3700))
            hints = lambda word, gloss, config: dict(lemma=word, Roots='dec(覆盖)', Mnemonic='甲板上摊牌')
            sync.memorize(db, 3700, {}, anki, hints)
            self.assertIn(('updateNoteFields', {'note': {'id': 7, 'fields': {'Roots': 'dec(覆盖)', 'Mnemonic': '甲板上摊牌'}}}), calls)
            self.assertEqual(db.execute('SELECT llm_done FROM words').fetchone(), (1,))

    def test_inflected_card_is_renamed_to_lemma_and_not_reimported(self):
        with tempfile.TemporaryDirectory() as directory:
            db = queue(directory, ('reserving', '保留', 5))
            calls = []
            def anki(action, **params):
                calls.append((action, params))
                if action == 'notesInfo':
                    return [{'noteId': 5, 'fields': {'Word': {'value': 'reserving'}}}]
                if action == 'findNotes':
                    return []
            sync.memorize(db, 100, {}, anki, lambda *a: dict(lemma='reserve', Roots='r', Mnemonic='m'))
            self.assertIn(('updateNoteFields', {'note': {'id': 5, 'fields': {'Word': 'reserve', 'Audio': '', 'Listen': ''}}}), calls)
            self.assertEqual(db.execute('SELECT word,note_id,enriched,audio_done,llm_done,tiered FROM words').fetchall(),
                             [('reserve', 5, 0, 0, 0, 0)])
            sync.collect(db, [{'queryText': 'reserving', 'queryFromLanguage': 'English', 'translatedResult': '保留'}], 200)
            self.assertEqual(db.execute('SELECT count(*) FROM words').fetchone(), (1,))

    def test_inflected_duplicate_of_existing_lemma_is_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            db = queue(directory, ('reserve', '保留', 9), ('reserving', '保留', 5))
            calls = []
            def anki(action, **params):
                calls.append((action, params))
                if action == 'notesInfo':
                    return [{'noteId': 5, 'fields': {'Word': {'value': 'x'}}}]
            hints = lambda word, *a: dict(lemma='reserve', Roots='r', Mnemonic='m')
            db.execute("UPDATE words SET llm_done=1 WHERE word='reserve'")
            sync.memorize(db, 100, {}, anki, hints)
            self.assertIn(('deleteNotes', {'notes': [5]}), calls)
            self.assertEqual(db.execute('SELECT word,note_id,llm_done FROM words').fetchall(), [('reserve', 9, 1)])

    def test_definitions_skip_names_and_stay_short(self):
        data = {'ec': {'word': {'trs': [{'pos': 'n.', 'tran': '一；二；三；四；五'},
                                        {'tran': '【名】 （Reserve）勒塞尔夫（人名）'}]}}}
        definition = sync.render_dictionary(data, 'reserve')['Definition']
        self.assertIn('一；二；三；四</div>', definition)
        self.assertNotIn('人名', definition)
        forms = sync.render_dictionary({'ec': {'word': {'trs': [{'tran': '保留'}], 'wfs': [
            {'wf': {'name': '复数', 'value': 'decks'}}, {'wf': {'name': '过去式', 'value': 'decked'}}]}}}, 'deck')['Forms']
        self.assertEqual(forms, '<span class="translation">复数</span> decks · <span class="translation">过去式</span> decked')

    def test_family_lists_stem_and_related_words(self):
        data = {'ec': {'word': {'trs': [{'pos': 'n.', 'tran': '仪式'}]}},
                'rel_word': {'stem': 'rite', 'rels': [{'rel': {'pos': 'adv.', 'words': [
                    {'word': 'ritually', 'tran': '仪式上地；依据仪式上地'}]}}]}}
        family = sync.render_dictionary(data, 'ritual')['Family']
        self.assertTrue(family.startswith('词干：rite<br>'))
        self.assertIn('ritually <span class="translation">仪式上地</span>', family)
        self.assertNotIn('依据', family)



APPLE_EPOCH = 978307200
RANKS = {'study': 50, 'stop': 100, 'assumption': 6000, 'gas': 3000, 'breach': 8000}


def looked_up(word, unix_time):
    return {'queryText': word, 'queryFromLanguage': 'English', 'translatedResult': '释义',
            'timestamp': unix_time - APPLE_EPOCH}


def note(note_id, audio='', listen='', cards=(1,)):
    return {'noteId': note_id, 'cards': list(cards),
            'fields': {'Audio': {'value': audio}, 'Listen': {'value': listen}}}


@patch.object(sync, 'RANKS', RANKS)
class TierTests(unittest.TestCase):
    def test_tier_uses_the_most_common_inflection_stem(self):
        self.assertEqual(sync.tier('studies'), 'core')
        self.assertEqual(sync.tier('stopped'), 'core')
        self.assertEqual(sync.tier('assumptions'), 'common')
        self.assertEqual(sync.tier('breaching'), 'common')
        self.assertEqual(sync.tier('backprop'), 'rare')

    def test_relookup_counts_after_an_hour_and_through_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
            db.execute("INSERT INTO aliases VALUES ('reserving','reserve')")
            # History is newest-first; case variants are separate records.
            sync.collect(db, [looked_up('Backprop', 10_000), looked_up('backprop', 5_000),
                              looked_up('reserve', 5_000)], 10_100)
            sync.collect(db, [looked_up('backprop', 10_000)], 10_400)
            sync.collect(db, [looked_up('backprop', 10_500), looked_up('reserving', 9_000)], 10_600)
            db.execute('UPDATE words SET tiered=1')
            sync.collect(db, [looked_up('backprop', 10_500)], 10_700)
            self.assertEqual(db.execute('SELECT word,lookups,tiered FROM words ORDER BY word').fetchall(),
                             [('backprop', 2, 1), ('reserve', 2, 1)])
            sync.collect(db, [looked_up('backprop', 20_000)], 20_100)
            self.assertEqual(db.execute("SELECT lookups,tiered FROM words WHERE word='backprop'").fetchone(), (3, 0))

    def test_existing_rows_use_their_import_time_as_last_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'queue.sqlite3'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE words(word TEXT PRIMARY KEY, meaning TEXT NOT NULL, seen REAL NOT NULL, note_id INTEGER)')
            db.execute("INSERT INTO words VALUES ('gas','气体',5000,1)")
            db.commit()
            db.close()
            db = sync.connect(path)
            sync.collect(db, [looked_up('gas', 4_900)], 10_000)
            self.assertEqual(db.execute('SELECT looked,lookups,tiered FROM words').fetchone(), (5000, 1, 0))
            sync.collect(db, [looked_up('gas', 9_000)], 10_000)
            self.assertEqual(db.execute('SELECT lookups FROM words').fetchone(), (2,))

    def classify(self, word, lookups=1, interval=0, info=None, listed=()):
        with tempfile.TemporaryDirectory() as directory:
            db = queue(directory, (word, '释义', 7))
            db.execute('UPDATE words SET lookups=?', (lookups,))
            calls = []
            def anki(action, **params):
                calls.append((action, params))
                if action == 'notesInfo':
                    return [info or note(7)]
                if action == 'cardsInfo':
                    return [{'cardId': 1, 'interval': interval}]
                if action == 'findNotes':
                    return list(listed)
                if action == 'findCards':
                    return [n * 10 for n in listed]
            sync.classify(db, 100, anki)
            self.assertEqual(db.execute('SELECT tiered FROM words').fetchone(), (1,))
            return [c for c in calls if c[0] not in ('notesInfo', 'cardsInfo')]

    def test_rare_new_card_is_suspended_and_tagged(self):
        self.assertEqual(self.classify('backprop'), [
            ('removeTags', {'notes': [7], 'tags': 'freq-core freq-common freq-rare relookup wordlist'}),
            ('addTags', {'notes': [7], 'tags': 'freq-rare'}),
            ('suspend', {'cards': [1]})])

    def test_mature_rare_card_keeps_being_reviewed(self):
        self.assertNotIn('suspend', [c[0] for c in self.classify('backprop', interval=21)])

    def test_relooked_rare_card_is_reactivated(self):
        calls = self.classify('backprop', lookups=2)
        self.assertIn(('addTags', {'notes': [7], 'tags': 'freq-rare relookup'}), calls)
        self.assertIn(('unsuspend', {'cards': [1]}), calls)

    def test_core_card_gets_a_listening_card_from_its_audio(self):
        calls = self.classify('gas', info=note(7, audio='[sound:gas.mp3]'))
        self.assertIn(('updateNoteFields', {'note': {'id': 7, 'fields': {'Listen': '[sound:gas.mp3]'}}}), calls)
        self.assertNotIn('suspend', [c[0] for c in calls])
        common = self.classify('breach', info=note(7, audio='[sound:b.mp3]'))
        self.assertEqual([c[0] for c in common], ['removeTags', 'addTags'])

    @patch.object(sync, 'WORDLIST_DECK', '英语::Oxford 3000')
    def test_word_in_wordlist_keeps_this_card_and_suspends_the_list_copy(self):
        calls = self.classify('backprop', listed=[55])
        self.assertEqual(calls, [
            ('findNotes', {'query': 'deck:"英语::Oxford 3000" "Word:backprop"'}),
            ('removeTags', {'notes': [7], 'tags': 'freq-core freq-common freq-rare relookup wordlist'}),
            ('addTags', {'notes': [7], 'tags': 'freq-common wordlist'}),
            ('addTags', {'notes': [55], 'tags': 'in-easydict'}),
            ('findCards', {'query': 'nid:55'}),
            ('suspend', {'cards': [550]})])

    def test_card_leaving_the_rare_tier_is_unsuspended(self):
        info = note(7)
        info['tags'] = ['freq-rare']
        self.assertIn(('unsuspend', {'cards': [1]}), self.classify('breach', info=info))
        self.assertNotIn('unsuspend', [c[0] for c in self.classify('breach')])

    def test_classify_failure_retries_later(self):
        with tempfile.TemporaryDirectory() as directory:
            db = queue(directory, ('gas', '气体', 7))
            def anki(action, **params):
                if action == 'notesInfo':
                    return [note(7)]
                raise RuntimeError('collection busy')
            sync.classify(db, 100, anki)
            self.assertEqual(db.execute('SELECT tiered,tier_retry_at FROM words').fetchone(), (0, 3700))

    def test_new_audio_also_fills_listening_field_for_core_words_only(self):
        with tempfile.TemporaryDirectory() as directory:
            db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
            db.executemany('INSERT INTO words(word,meaning,seen,note_id) VALUES (?,?,1,?)',
                           [('gas', '气体', 1), ('breach', '违反', 2)])
            db.commit()
            updates = []
            def anki(action, **params):
                if action == 'notesInfo':
                    return [note(params['notes'][0])]
                if action == 'storeMediaFile':
                    return params['filename']
                if action == 'updateNoteFields':
                    updates.append(params['note'])
            sync.attach_audio(db, 100, anki, lambda word: pathlib.Path(word + '.mp3'))
            self.assertEqual(updates, [
                {'id': 1, 'fields': {'Audio': '[sound:gas.mp3]', 'Listen': '[sound:gas.mp3]'}},
                {'id': 2, 'fields': {'Audio': '[sound:breach.mp3]'}}])

    def test_model_gains_listening_template_once(self):
        calls = []
        templates = {'英文 → 中文': {}}
        def anki(action, **params):
            calls.append(action)
            if action == 'modelFieldNames':
                return sync.RICH_FIELDS
            if action == 'modelTemplates':
                return templates
        sync.setup_model(anki)
        self.assertEqual(calls.count('modelTemplateAdd'), 1)
        templates['听音 → 中文'] = {}
        sync.setup_model(anki)
        self.assertEqual(calls.count('modelTemplateAdd'), 1)
        self.assertIn('{{#Listen}}', sync.LISTEN_FRONT)

    def test_wordlist_note_type_gets_listening_layout_and_style_once(self):
        state = {'css': '.card {}'}
        calls = []
        def anki(action, **params):
            calls.append((action, params))
            if action == 'findNotes': return [7, 8]
            if action == 'notesInfo': return [{'modelName': 'Oxford'}]
            if action == 'modelStyling': return {'css': state['css']}
            if action == 'modelFieldNames': return ['Key', 'Word', 'Hint', 'Meaning', 'Audio']
            if action == 'modelTemplates': return {'英 → 中': {}}
            if action == 'updateModelStyling': state['css'] = params['model']['css']
        with patch.object(sync, 'WORDLIST_DECK', 'Parent::Oxford'):
            sync.style_wordlist(anki)
            sync.style_wordlist(anki)
        [update] = [p['model'] for a, p in calls if a == 'updateModelTemplates']
        sides = update['templates']['英 → 中']
        self.assertEqual(update['name'], 'Oxford')
        self.assertNotIn('{{Word}}', sides['Front'].split('{{^Audio}}')[0])
        self.assertIn('{{Hint}}', sides['Front'])
        self.assertNotIn('Usage', sides['Back'])
        self.assertIn(sync.STYLE_VERSION, state['css'])
        # The back is the lookup card's, so every field it names is added first.
        added = [p['fieldName'] for a, p in calls if a == 'modelFieldAdd']
        self.assertEqual(added, sync.WORDLIST_RICH_FIELDS)
        self.assertLess(max(i for i, c in enumerate(calls) if c[0] == 'modelFieldAdd'),
                        next(i for i, c in enumerate(calls) if c[0] == 'updateModelTemplates'))
        for name in ('Roots', 'Mnemonic', 'Examples', 'Phonetic', 'Meaning'):
            self.assertIn('{{' + name + '}}', sides['Back'])

    def test_wordlist_without_audio_field_is_left_alone(self):
        def anki(action, **params):
            if action == 'findNotes': return [7]
            if action == 'notesInfo': return [{'modelName': 'Basic'}]
            if action == 'modelStyling': return {'css': ''}
            if action == 'modelFieldNames': return ['Word', 'Meaning']
            if action == 'modelTemplates': return {'Card 1': {}}
            raise AssertionError(action)
        sync._reported.clear()
        with patch.object(sync, 'WORDLIST_DECK', 'Parent::List'), self.assertLogs(level='WARNING'):
            sync.style_wordlist(anki)

    def test_missing_frequency_list_disables_tiering_with_a_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(sync.load_ranks(pathlib.Path(directory) / 'missing.txt'), {})
            db = queue(directory, ('gas', '气体', 7))
            def anki(action, **params):
                if action == 'getActiveProfile': return sync.PROFILE
                if action == 'modelNames': return [sync.MODEL]
                if action == 'modelFieldNames': return sync.RICH_FIELDS
                if action == 'modelStyling': return {'css': sync.STYLE_VERSION}
                raise AssertionError(action)
            sync._reported.clear()
            with patch.object(sync, 'RANKS', {}), self.assertLogs(level='WARNING') as logs:
                sync.sync(db, 100, anki, config=lambda: None)
            self.assertTrue(any('word_frequency.txt' in line for line in logs.output))


class AudioSourceTests(unittest.TestCase):
    def test_youdao_audio_is_preferred_and_missing_words_fall_back_to_speech(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            class Reply(io.BytesIO):
                headers = type('H', (), {'get_content_type': staticmethod(lambda: 'audio/mpeg')})()
                def __enter__(self): return self
                def __exit__(self, *exc): return False
            with patch.object(sync.urllib.request, 'urlopen', return_value=Reply(b'x' * 2000)) as opened:
                path = sync.youdao_audio('gas', folder)
                self.assertTrue(path.name.startswith('easydict_yd_'))
                self.assertEqual(sync.youdao_audio('gas', folder), path)  # cached
                self.assertEqual(opened.call_count, 1)
            missing = urllib.error.HTTPError('u', 500, 'no audio', {}, None)
            with patch.object(sync.urllib.request, 'urlopen', side_effect=missing):
                self.assertIsNone(sync.youdao_audio('xyzzy', folder))
            with patch.object(sync.urllib.request, 'urlopen', side_effect=urllib.error.URLError('offline')):
                with self.assertRaises(RuntimeError):
                    sync.youdao_audio('other', folder)
            with patch.object(sync, 'ROOT', folder), patch.object(sync, 'youdao_audio', return_value=None), \
                    patch.object(sync, 'speak', return_value=folder / 'spoken.mp3') as spoken:
                self.assertEqual(sync.make_audio('xyzzy'), folder / 'spoken.mp3')
                spoken.assert_called_once()

    @patch.object(sync, 'RANKS', {})
    def test_synthesized_audio_is_replaced_but_other_audio_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            db = sync.connect(pathlib.Path(directory) / 'queue.sqlite3')
            for word, note in (('gas', 1), ('fee', 2)):
                db.execute('INSERT INTO words(word,meaning,seen,note_id) VALUES (?,?,?,?)', (word, '义', 1, note))
            db.commit()
            audio = {1: '[sound:easydict_0123456789abcdef01234567.mp3]', 2: '[sound:mine.mp3]'}
            updates = []
            def anki(action, **params):
                if action == 'notesInfo':
                    note = params['notes'][0]
                    return [{'fields': {'Audio': {'value': audio[note]}, 'Listen': {'value': audio[note] if note == 1 else ''}}}]
                if action == 'storeMediaFile':
                    return params['filename']
                if action == 'updateNoteFields':
                    updates.append(params['note'])
            sync.attach_audio(db, 100, anki, lambda word: pathlib.Path('easydict_yd_' + word + '.mp3'))
            self.assertEqual(updates, [{'id': 1, 'fields': {'Audio': '[sound:easydict_yd_gas.mp3]',
                                                            'Listen': '[sound:easydict_yd_gas.mp3]'}}])

    def test_queue_from_v3_redoes_audio_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / 'queue.sqlite3'
            db = sync.connect(path)
            db.execute('INSERT INTO words(word,meaning,seen,note_id,audio_done) VALUES (?,?,?,?,1)', ('gas', '气', 1, 5))
            db.execute('PRAGMA user_version=3')
            db.commit()
            db.close()
            self.assertEqual(sync.connect(path).execute('SELECT audio_done FROM words').fetchone(), (0,))
            db = sync.connect(path)
            db.execute('UPDATE words SET audio_done=1')
            db.commit()
            self.assertEqual(sync.connect(path).execute('SELECT audio_done FROM words').fetchone(), (1,))


class CardTemplateTests(unittest.TestCase):
    def test_extra_sections_start_collapsed_and_contrast_shows(self):
        self.assertNotIn(' open>', sync.DETAILS)
        self.assertIn('{{Contrast}}', sync.DETAILS)
        self.assertIn('Contrast', sync.RICH_FIELDS)


class LeechTests(unittest.TestCase):
    def test_parse_leech_escapes_and_highlights_the_word(self):
        fields = sync.parse_leech('{"contrast": "≠ proprietor <b>", "example": "A proprietary API.", '
                                  '"translation": "专有 API"}', 'proprietary')
        self.assertIn('&lt;b&gt;', fields['Contrast'])
        self.assertIn('<b>proprietary</b>', fields['Contrast'])
        with self.assertRaises(ValueError):
            sync.parse_leech('{"example": "x"}', 'word')

    def test_leeches_get_one_hint_and_failures_wait_an_hour(self):
        calls = []
        def anki(action, **params):
            calls.append((action, params))
            if action == 'findNotes':
                return [7, 8]
            if action == 'notesInfo':
                return [{'noteId': n, 'fields': {'Word': {'value': f'w{n}'}, 'Meaning': {'value': '义'}}}
                        for n in params['notes']]
        def generate(word, gloss, config):
            if word == 'w8':
                raise RuntimeError('LLM down')
            return {'Contrast': 'hint for ' + word}
        sync._leech_retry.clear()
        with self.assertLogs(level='WARNING'):
            sync.coach_leeches(anki, {}, 100, generate)
        self.assertIn(('updateNoteFields', {'note': {'id': 7, 'fields': {'Contrast': 'hint for w7'}}}), calls)
        self.assertIn(('addTags', {'notes': [7], 'tags': 'leech-hint'}), calls)
        self.assertNotIn(('addTags', {'notes': [8], 'tags': 'leech-hint'}), calls)
        self.assertIn('-tag:leech-hint', calls[0][1]['query'])
        calls.clear()
        sync.coach_leeches(anki, {}, 200, generate)
        self.assertEqual(calls[1][1]['notes'], [7])  # note 8 waits until its retry time


class WordListTests(unittest.TestCase):
    def setUp(self):
        sync._wordlist_retry.clear()
        self.calls, self.tagged = [], []
        self.notes = {
            1: {'Word': 'hobby', 'Meaning': 'n. 爱好', 'Hint': ''},
            2: {'Word': 'like', 'Meaning': 'prep. 像', 'Hint': 'similar'},
            3: {'Word': 'a, an', 'Meaning': 'art. 一', 'Hint': ''},
            4: {'Word': 'o’clock', 'Meaning': 'adv. 点钟', 'Hint': ''},
        }
        self.phases = {'-is:new -is:suspended': [1], '-is:suspended': [1, 2, 3], '': [1, 2, 3, 4]}

    def anki(self, action, **params):
        self.calls.append((action, params))
        if action == 'addTags':
            self.tagged += params['notes']
        if action == 'findNotes':
            query = params['query']
            self.assertIn('-tag:easydict-rich -tag:in-easydict', query)
            phase = query.split('-tag:in-easydict')[1].strip()
            return [n for n in self.phases[phase] if n not in self.tagged]
        if action == 'notesInfo':
            return [{'noteId': n, 'fields': {k: {'value': v} for k, v in self.notes[n].items()}}
                    for n in params['notes']]

    def run_enrich(self, fetch, generate=None, now=100):
        generate = generate or (lambda word, gloss, config: {'lemma': word, 'Roots': 'r:' + word, 'Mnemonic': gloss})
        with patch.object(sync, 'WORDLIST_DECK', 'Parent::Oxford'):
            sync.enrich_wordlist(self.anki, {}, now, fetch, generate)
        return {p['note']['id']: p['note']['fields'] for a, p in self.calls if a == 'updateNoteFields'}

    def test_notes_get_dictionary_entry_and_hints_in_study_order(self):
        looked = []
        def fetch(word):
            looked.append(word)
            if word == "o'clock":
                raise ValueError('Youdao response has no "ec" entry')
            return {'Definition': 'def:' + word, 'Examples': 'ex:' + word}
        updates = self.run_enrich(fetch)
        self.assertEqual(looked, ['hobby', 'like', 'a', "o'clock"])
        self.assertEqual(updates[1], {'Definition': 'def:hobby', 'Examples': 'ex:hobby',
                                      'Roots': 'r:hobby', 'Mnemonic': 'n. 爱好'})
        self.assertNotIn('Definition', updates[2])  # One sense of "like": keep the list's meaning.
        self.assertEqual(updates[2]['Examples'], 'ex:like')
        self.assertEqual(updates[4], {'Roots': "r:o'clock", 'Mnemonic': 'adv. 点钟'})
        self.assertEqual(self.tagged, [1, 2, 3, 4])

    def test_service_failure_waits_an_hour_without_tagging(self):
        def fetch(word):
            if word == 'like':
                raise RuntimeError('Youdao unreachable: timed out')
            return {}
        with self.assertLogs(level='WARNING'):
            self.run_enrich(fetch)
        self.assertEqual(self.tagged, [1, 3, 4])
        self.calls.clear()
        self.run_enrich(lambda word: self.fail('note 2 waits'), now=200)
        self.assertEqual(self.calls[-1][0], 'findNotes')

    def test_budget_stops_the_backfill(self):
        with patch.object(sync.time, 'monotonic', side_effect=[0, 0, 500, 500, 500]):
            updates = self.run_enrich(lambda word: {})
        self.assertEqual(list(updates), [1])

    def test_leech_hints_cover_word_list_notes(self):
        queries = []
        def anki(action, **params):
            if action == 'findNotes':
                queries.append(params['query'])
            return []
        with patch.object(sync, 'WORDLIST_DECK', 'Parent::Oxford'):
            sync.coach_leeches(anki, {}, 100)
        self.assertIn('OR deck:"Parent::Oxford"', queries[0])


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = sync.connect(pathlib.Path(self.directory.name) / 'queue.sqlite3')
        self.alerts = []

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def at(self, hour, day=14):
        return time.mktime((2026, 12, day, hour, 5, 0, 0, 0, -1))

    def remind(self, now, stats):
        def anki(action, **params):
            if stats is None:
                raise sync.AnkiUnavailable('closed')
            return {'1': stats}
        with patch.object(sync, 'REMIND_AT', '21:00'):
            sync.remind(self.db, now, anki, self.alerts.append)

    def test_alerts_once_a_day_after_the_set_time_while_cards_are_left(self):
        left = {'new_count': 5, 'learn_count': 1, 'review_count': 10}
        self.remind(self.at(20), left)
        self.assertEqual(self.alerts, [])
        self.remind(self.at(21), left)
        self.remind(self.at(22), left)
        self.assertEqual(self.alerts, ['今天还有 16 张卡没背（复习 11，新卡 5）。'])
        self.remind(self.at(21, day=15), left)
        self.assertEqual(len(self.alerts), 2)

    def test_finished_day_is_quiet_and_closed_anki_still_gets_a_nudge(self):
        self.remind(self.at(21), {'new_count': 0, 'learn_count': 0, 'review_count': 0})
        self.remind(self.at(23), {'new_count': 3, 'learn_count': 0, 'review_count': 0})
        self.assertEqual(self.alerts, [])
        self.remind(self.at(21, day=15), None)
        self.assertEqual(self.alerts, ['今天的单词背了吗？打开 Anki 看看。'])

    def test_disabled_without_a_time(self):
        sync.remind(self.db, self.at(23), lambda *a, **k: self.fail('no Anki call'), self.alerts.append)
        self.assertEqual(self.alerts, [])


class DependencyLogTests(unittest.TestCase):
    def test_persistent_problem_is_logged_once_and_recovery_noted(self):
        sync._reported.clear()
        with self.assertLogs(level='INFO') as logs:
            sync.report('LLM settings', 'missing')
            sync.report('LLM settings', 'missing')
            sync.report('LLM settings', None)
        self.assertEqual([r.getMessage() for r in logs.records], ['missing', 'LLM settings recovered'])

    def test_errors_name_the_changed_interface(self):
        with self.assertRaisesRegex(ValueError, 'no "ec" entry.*keys: input, meta'):
            sync.render_dictionary({'input': 'x', 'meta': {}}, 'x')
        with self.assertRaisesRegex(ValueError, 'invalid JSON: {bad'):
            sync.parse_memory('{bad}', 'x')

    def test_http_errors_keep_service_and_reason(self):
        error = urllib.error.HTTPError('https://llm', 401, 'Unauthorized', {}, io.BytesIO(b'{"error":"invalid key"}'))
        with patch('urllib.request.urlopen', side_effect=error):
            with self.assertRaisesRegex(RuntimeError, 'LLM HTTP 401: {"error":"invalid key"}'):
                sync.fetch_json('LLM', None, 1)

    def test_history_format_change_is_explicit(self):
        changed = plistlib.dumps(['{"text": "deck"}'])
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, changed, b'')
        with patch('subprocess.run', side_effect=run):
            with self.assertRaisesRegex(RuntimeError, "history format changed.*found \\['text'\\]"):
                sync.read_history()


if __name__ == '__main__':
    unittest.main()
