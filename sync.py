#!/usr/bin/env python3
"""Local Easydict history -> durable SQLite queue -> AnkiConnect."""
import argparse
import fcntl
import html
import hashlib
import json
import logging
import os
import pathlib
import plistlib
import re
import sqlite3
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse

ROOT = pathlib.Path(os.environ.get('EASYDICT_ANKI_DATA_DIR',
                    pathlib.Path.home() / 'Library/Application Support/EasydictAnkiSync'))
DECK = os.environ.get('EASYDICT_ANKI_DECK', 'Easydict 生词')
MODEL = 'Easydict English-Chinese'
PROFILE = os.environ.get('EASYDICT_ANKI_PROFILE', 'User 1')
POLL_SECONDS = int(os.environ.get('EASYDICT_ANKI_POLL_SECONDS', '300'))
VOICE = os.environ.get('EASYDICT_ANKI_VOICE', 'Samantha')
FFMPEG = os.environ.get('EASYDICT_ANKI_FFMPEG') or shutil.which('ffmpeg')
# Local time (HH:MM) for a once-a-day alert while cards are left; empty disables it.
REMIND_AT = os.environ.get('EASYDICT_ANKI_REMIND_AT', '')
STUDY_DECK = DECK.split('::')[0]  # The parent deck you study from.
# Optional premade list deck (e.g. Oxford 3000) whose notes have a Word field.
WORDLIST_DECK = os.environ.get('EASYDICT_ANKI_WORDLIST_DECK', '')
if POLL_SECONDS < 60:
    raise ValueError('EASYDICT_ANKI_POLL_SECONDS must be at least 60')
RICH_FIELDS = ['Phonetic', 'Definition', 'Forms', 'Examples', 'Related', 'Source', 'Audio',
               'Family', 'Roots', 'Mnemonic', 'Listen', 'Contrast']
WORD = re.compile(r"[a-z]+(?:[-'][a-z]+)*")
# Ranks 1..10000 from wordfreq; see THIRD_PARTY.md.
FREQUENCY_FILE = pathlib.Path(__file__).with_name('word_frequency.txt')
CORE_RANK, COMMON_RANK = 5000, 10000
TIER_TAGS = 'freq-core freq-common freq-rare relookup wordlist'
MATURE_DAYS = 21
LEECH_HINT_TAG = 'leech-hint'
RICH_TAG = 'easydict-rich'  # Word-list notes that already carry the dictionary entry and hints.
WORDLIST_SECONDS = 120  # Per scan, so new lookups are not held up by the word-list backfill.
RELOOKUP_SECONDS = 3600
APPLE_EPOCH = 978307200  # Easydict timestamps count seconds from 2001-01-01.
# Bump when CSS or templates change; existing note types are refreshed once.
STYLE_VERSION = 'easydict-card-v6'
CSS = '''/* ''' + STYLE_VERSION + ''' */
.card {
  --paper: #faf9f6;
  --ink: #242f2b;
  --muted: #5b6962;
  --accent: #35685f;
  --rule: #d8dfd9;
  --wash: #edf2ed;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
  font-size: 17px;
  line-height: 1.6;
  text-align: left;
  color: var(--ink);
  background: var(--paper);
  margin: 0;
  padding: 20px 24px 40px;
  -webkit-font-smoothing: antialiased;
}
.entry { max-width: 680px; margin: 0 auto; overflow-wrap: anywhere; }
.word {
  font-family: Georgia, "Times New Roman", serif;
  font-size: clamp(28px, 5vw, 36px);
  font-weight: 500;
  line-height: 1.2;
  letter-spacing: -0.02em;
  margin: 4px 0 4px;
}
.phonetic { color: var(--muted); font-size: 14px; line-height: 1.6; }
.phonetic span { display: inline-block; margin-right: 16px; }
.prompt { color: var(--muted); font-size: 15px; margin: 24px 0 8px; }
#answer { border: 0; border-top: 1px solid var(--rule); margin: 14px 0 10px; }
.sense { margin: 4px 0; }
.pos { display: inline-block; font-size: 14px; color: var(--accent); font-style: italic; margin-right: 8px; }
h2, summary { color: var(--muted); font-size: 13px; font-weight: 600; }
h2 { margin: 16px 0 6px; }
.example { margin: 0 0 10px; font-size: 16px; }
.example b { color: var(--accent); font-weight: 650; }
.translation { color: var(--muted); font-size: 14px; margin-top: 1px; }
.forms, .related, .family { font-size: 15px; line-height: 1.7; margin: 2px 0 8px; }
.forms .translation, .family .translation, .related .translation { display: inline; }
.memory { margin: 12px 0 4px; padding: 6px 12px; border-left: 3px solid var(--accent);
  background: var(--wash); border-radius: 0 6px 6px 0; font-size: 15px; line-height: 1.6; }
.memory div + div { margin-top: 2px; }
.memory .example { margin: 4px 0 0; font-size: 15px; }
.label { display: inline-block; min-width: 2.6em; color: var(--accent); font-size: 13px; font-weight: 600; }
.extra { border-top: 1px solid var(--rule); margin-top: 10px; }
.extra + .extra { margin-top: 0; }
summary { padding: 6px 0 2px; cursor: pointer; }
summary:hover { color: var(--accent); }
.source { font-size: 12px; color: var(--muted); margin-top: 16px; }
a { color: var(--accent); text-underline-offset: 4px; }
.source a { color: inherit; }
.replay-button { display: inline-flex; vertical-align: middle; margin-left: 4px; padding: 4px; }
.replay-button svg { width: 26px; height: 26px; }
.replay-button svg circle { fill: var(--wash); stroke: var(--rule); }
.replay-button svg path { fill: var(--accent); }
.replay-button:hover svg circle { stroke: var(--accent); }
a:focus-visible, summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: 4px; }
::selection { background: #cde4da; color: #152e27; }
.nightMode.card, .night_mode.card {
  --paper: #202724;
  --ink: #e8ede9;
  --muted: #b2c0b7;
  --accent: #a2d2bf;
  --rule: #44564b;
  --wash: #2b3830;
}
@media (max-width: 480px) {
  .card { padding: 14px 16px 28px; font-size: 16px; }
  .example { font-size: 15px; }
}
'''
FRONT = '<div class="entry"><div class="word">{{Word}} {{Audio}}</div>{{#Phonetic}}<div class="phonetic">{{Phonetic}}</div>{{/Phonetic}}</div>'
DETAILS = '''<div class="entry"><hr id="answer">
{{#Definition}}<div class="definitions">{{Definition}}</div>{{/Definition}}
{{^Definition}}<div class="definitions">{{Meaning}}</div>{{/Definition}}
{{#Roots}}<div class="memory"><div><span class="label">词根</span>{{Roots}}</div>{{#Mnemonic}}<div><span class="label">助记</span>{{Mnemonic}}</div>{{/Mnemonic}}{{#Contrast}}<div><span class="label">辨析</span>{{Contrast}}</div>{{/Contrast}}</div>{{/Roots}}
{{^Roots}}{{#Contrast}}<div class="memory"><div><span class="label">辨析</span>{{Contrast}}</div></div>{{/Contrast}}{{/Roots}}
{{#Examples}}<h2>例句</h2>{{Examples}}{{/Examples}}
{{#Forms}}<details class="extra"><summary>词形变化</summary><div class="forms">{{Forms}}</div></details>{{/Forms}}
{{#Family}}<details class="extra"><summary>同根词</summary><div class="family">{{Family}}</div></details>{{/Family}}
{{#Related}}<details class="extra"><summary>近义词</summary><div class="related">{{Related}}</div></details>{{/Related}}
{{#Source}}<div class="source">{{Source}}</div>{{/Source}}</div>'''
BACK = '{{FrontSide}}' + DETAILS
# Generated only for notes whose Listen field holds audio (core-frequency words).
LISTEN_FRONT = '{{#Listen}}<div class="entry"><div class="prompt">听音，回想词义</div>{{Listen}}</div>{{/Listen}}'
LISTEN_BACK = FRONT + DETAILS
TEMPLATES = {'英文 → 中文': {'Front': FRONT, 'Back': BACK},
             '听音 → 中文': {'Front': LISTEN_FRONT, 'Back': LISTEN_BACK}}
WORDLIST_FIELDS = {'Word', 'Meaning', 'Audio'}
# Added to the word-list note type so its back can show DETAILS like a lookup card.
WORDLIST_RICH_FIELDS = ['Phonetic', 'Definition', 'Examples', 'Forms', 'Family', 'Related', 'Source',
                        'Roots', 'Mnemonic', 'Contrast']


def wordlist_templates(fields):
    """Listening-only card for a premade list: its words also turn up in reading, so train the ear.

    The back is the lookup card's; `fields` must already include WORDLIST_RICH_FIELDS.
    """
    optional = lambda name, markup: markup if name in fields else ''
    hint = optional('Hint', '{{#Hint}}<div class="phonetic">{{Hint}}</div>{{/Hint}}')
    usage = optional('Usage', '{{#Usage}}<div class="phonetic">{{Usage}}</div>{{/Usage}}')
    front = ('<div class="entry">{{#Audio}}<div class="prompt">听音，回想词义</div>{{Audio}}' + hint
             + '{{/Audio}}{{^Audio}}<div class="word">{{Word}}</div>{{/Audio}}</div>')
    back = ('<div class="entry"><div class="word">{{Word}} {{Audio}}</div>'
            '{{#Phonetic}}<div class="phonetic">{{Phonetic}}</div>{{/Phonetic}}' + usage + '</div>' + DETAILS)
    return {'Front': front, 'Back': back}


def load_ranks(path):
    try:
        words = path.read_text(encoding='utf-8').split()
    except OSError:
        return {}
    return {word: rank for rank, word in enumerate(words, 1)}


RANKS = load_ranks(FREQUENCY_FILE)


def stems(word):
    """The word plus plausible uninflected forms: studies→study, stopped→stop."""
    found = {word}
    for suffix, replacement in (("'s", ''), ('ies', 'y'), ('es', ''), ('s', ''), ('ied', 'y'),
                                ('ed', ''), ('ed', 'e'), ('ing', ''), ('ing', 'e')):
        if word.endswith(suffix) and len(word) - len(suffix) >= 2:
            stem = word[:-len(suffix)] + replacement
            found.add(stem)
            if not replacement and len(stem) > 2 and stem[-1] == stem[-2]:
                found.add(stem[:-1])
    return found


def tier(word):
    rank = min((RANKS[s] for s in stems(word) if s in RANKS), default=None)
    if rank is None or rank > COMMON_RANK:
        return 'rare'
    return 'core' if rank <= CORE_RANK else 'common'


def fetch_json(service, request, timeout):
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode('utf-8', 'replace')
        raise RuntimeError(f'{service} HTTP {exc.code}: {clip(body, 200)}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'{service} unreachable: {exc.reason}') from exc
    except ValueError as exc:
        raise RuntimeError(f'{service} returned non-JSON: {exc}') from exc


def dictionary_fields(word):
    """Use the Youdao V4 request/field mapping used by Easydict (GPL-3.0).

    Reference: tisfeng/Easydict YoudaoService+Dict.swift, EZQueryResult+DictV4.swift;
    official Anki field organization: PR #1241. See THIRD_PARTY.md.
    """
    salt = hashlib.md5((word + 'webdict').encode()).hexdigest()
    t = len(word + 'webdict') % 10
    sign = hashlib.md5(f'web{word}{t}Mk6hqtUp33DGGtoS63tTJbMUYjRrG1Lu{salt}'.encode()).hexdigest()
    params = dict(q=word, le='en', client='web', t=t, sign=sign, keyfrom='webdict')
    request = urllib.request.Request('https://dict.youdao.com/jsonapi_s?doctype=json&jsonversion=4',
                                    data=urllib.parse.urlencode(params).encode())
    return render_dictionary(fetch_json('Youdao', request, 12), word)


def render_dictionary(data, word):
    if not isinstance(data.get('ec'), dict):
        # Unknown words also lack "ec"; the key list shows whether the format changed.
        raise ValueError(f'Youdao response has no "ec" entry (keys: {", ".join(sorted(data)) or "none"})')
    entry = data['ec'].get('word') or {}
    if not entry.get('trs'):
        raise ValueError('Youdao entry has no definitions ("ec.word.trs")')
    returned = entry.get('return-phrase', word).strip().lower()
    if returned != word:
        raise ValueError('Dictionary returned a different word')
    esc = lambda s: html.escape(str(s), quote=True)
    phonetic = ''.join(f'<span>{label} /{esc(entry[key])}/</span>'
                       for label, key in [('英', 'ukphone'), ('美', 'usphone')] if entry.get(key))
    # Keep a card scannable: skip personal-name senses and show four glosses per part of speech.
    definitions = ''.join(f'<div class="sense"><span class="pos">{esc(item.get("pos", ""))}</span>'
                          f'{esc("；".join(item["tran"].split("；")[:4]))}</div>'
                          for item in entry['trs'] if item.get('tran') and not item['tran'].startswith('【名】'))
    forms = ' · '.join(f'<span class="translation">{esc(item["wf"].get("name", ""))}</span> {esc(item["wf"]["value"])}'
                       for item in entry.get('wfs', []) if (item.get('wf') or {}).get('value'))
    examples = []
    for item in (data.get('blng_sents_part') or {}).get('sentence-pair', [])[:2]:
        if item.get('sentence') and item.get('sentence-translation'):
            english = esc(item['sentence'])
            english = re.sub(r'(?i)\b' + re.escape(word) + r'\b', lambda m: '<b>' + m[0] + '</b>', english)
            examples.append(f'<div class="example"><div>{english}</div><div class="translation">{esc(item["sentence-translation"])}</div></div>')
    related = '<br>'.join(f'{esc(item.get("pos", ""))} {esc(", ".join(item.get("ws", [])))} — {esc(item.get("tran", ""))}'
                         for item in (data.get('syno') or {}).get('synos', []) if item.get('ws'))
    rel = data.get('rel_word') or {}
    family = [f'<span class="pos">{esc(group["rel"].get("pos", ""))}</span>{esc(item["word"])} '
              f'<span class="translation">{esc(item.get("tran", "").split("；")[0])}</span>'
              for group in rel.get('rels', []) if group.get('rel')
              for item in group['rel'].get('words', []) if item.get('word')][:6]
    if family and rel.get('stem') and rel['stem'] != word:
        family.insert(0, f'词干：{esc(rel["stem"])}')
    return dict(Phonetic=phonetic, Definition=definitions, Forms=forms,
                Examples=''.join(examples), Related=related, Family='<br>'.join(family),
                Source=f'<a href="https://dict.youdao.com/result?word={urllib.parse.quote(word)}&lang=en">有道词典</a>')


def setup_model(call= None):
    call = call or api
    names = call('modelFieldNames', modelName=MODEL)
    for name in RICH_FIELDS:
        if name not in names:
            call('modelFieldAdd', modelName=MODEL, fieldName=name)
    call('updateModelStyling', model={'name': MODEL, 'css': CSS})
    existing = call('modelTemplates', modelName=MODEL) or {}
    for name, sides in TEMPLATES.items():
        if name not in existing:
            call('modelTemplateAdd', modelName=MODEL, template={'Name': name, **sides})
    call('updateModelTemplates', model={'name': MODEL, 'templates': TEMPLATES})


def style_wordlist(call):
    """Give the word-list note type the lookup cards' fields and style; the two-button add-on keys on it."""
    ids = call('findNotes', query=f'deck:"{WORDLIST_DECK}"')
    if not ids:
        return
    model = call('notesInfo', notes=ids[:1])[0]['modelName']
    if model == MODEL or STYLE_VERSION in (call('modelStyling', modelName=model) or {}).get('css', ''):
        return
    fields = call('modelFieldNames', modelName=model)
    templates = call('modelTemplates', modelName=model) or {}
    if not WORDLIST_FIELDS <= set(fields) or len(templates) != 1:
        report('Word list style', f'Word-list note type {model!r} left unstyled: it needs fields '
               f'{", ".join(sorted(WORDLIST_FIELDS))} and exactly one card template')
        return
    for name in WORDLIST_RICH_FIELDS:
        if name not in fields:
            call('modelFieldAdd', modelName=model, fieldName=name)
            fields = [*fields, name]
    call('updateModelTemplates', model={'name': model, 'templates': {next(iter(templates)): wordlist_templates(fields)}})
    call('updateModelStyling', model={'name': model, 'css': CSS})
    report('Word list style', None)
    logging.info('Updated word-list card style to %s', STYLE_VERSION)


def enrich(db, now, call=None, fetch=dictionary_fields):
    call = call or api
    rows = db.execute('SELECT word,note_id,rich_json FROM words WHERE note_id IS NOT NULL AND enriched=0 AND retry_at<=? LIMIT 3', (now,)).fetchall()
    for word, note_id, cached in rows:
        try:
            notes = call('notesInfo', notes=[note_id])
            if not notes or not notes[0] or not notes[0].get('fields'):
                db.execute('UPDATE words SET enriched=1 WHERE word=?', (word,))
                db.commit()
                continue
            fields = json.loads(cached) if cached else fetch(word)
            db.execute('UPDATE words SET rich_json=? WHERE word=?', (json.dumps(fields, ensure_ascii=False), word))
            db.commit()
            call('updateNoteFields', note={'id': note_id, 'fields': fields})
            db.execute('UPDATE words SET enriched=1 WHERE word=?', (word,))
            logging.info('Enriched note %s', note_id)
        except AnkiUnavailable:
            raise
        except Exception as exc:
            db.execute('UPDATE words SET retry_at=? WHERE word=?', (now + 3600, word))
            logging.warning('Dictionary enrichment deferred for note %s: %s', note_id, exc)
        db.commit()


MEMORY_PROMPT = """你为中文母语、注意力容易分散的英语学习者制作单词卡的记忆提示。只输出一个 JSON 对象，不要代码块，只含三个键：
"lemma"：仅当该词只是另一个词的屈折变化（复数、第三人称单数、-ing、过去式、过去分词、比较级、最高级），且自身没有独立的常用词义时，填原形小写；否则填该词本身。
"roots"：词素拆解，格式如「re-(回) + serve(保存) → 留着备用」。不可拆分的词，用一句话说明来源语言、原词和原义。不确定时写通行说法，不要编造。不超过 40 个汉字。
"mnemonic"：一句有画面感的助记，把词形或读音与核心词义连起来，不要冒充词源。不超过 30 个汉字。"""


def llm_config():
    """Reuse the OpenAI-compatible service configured in Easydict; env vars override."""
    def pref(name):
        result = subprocess.run(['/usr/bin/defaults', 'read', 'com.izual.Easydict', name],
                                capture_output=True, text=True, timeout=5)
        return result.stdout.strip() if result.returncode == 0 else ''
    config = {key: os.environ.get('EASYDICT_ANKI_LLM_' + key.upper()) or pref(name)
              for key, name in [('url', 'EZDeepSeekEndPointKey'), ('key', 'EZDeepSeekAPIKey'),
                                ('model', 'EZDeepSeekModelKey')]}
    return config if all(config.values()) else None


def clip(text, limit):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def parse_memory(content, word):
    match = re.search(r'\{.*\}', re.sub(r'(?s)<think>.*?</think>', '', content), re.S)
    try:
        data = json.loads(match[0]) if match else {}
    except ValueError as exc:
        raise ValueError(f'LLM returned invalid JSON: {clip(content, 120)}') from exc
    roots, mnemonic = clip(data.get('roots'), 60), clip(data.get('mnemonic'), 45)
    if not roots and not mnemonic:
        raise ValueError(f'LLM returned no memory hints: {clip(content, 120)}')
    lemma = str(data.get('lemma') or word).strip().lower()
    return dict(lemma=lemma if WORD.fullmatch(lemma) else word,
                Roots=html.escape(roots), Mnemonic=html.escape(mnemonic))


def ask_llm(system, word, gloss, config):
    body = {'model': config['model'], 'temperature': 0.3, 'messages': [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': f'单词：{word}\n释义参考：{gloss}'}]}
    request = urllib.request.Request(config['url'], data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + config['key']})
    data = fetch_json('LLM', request, 60)
    try:
        return data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f'LLM response format unexpected: {clip(json.dumps(data, ensure_ascii=False), 200)}') from exc


def memory_fields(word, gloss, config):
    return parse_memory(ask_llm(MEMORY_PROMPT, word, gloss, config), word)


LEECH_PROMPT = """学习者在 Anki 里反复记不住下面这个英语单词。只输出一个 JSON 对象，不要代码块，只含三个键：
"contrast"：先指出最容易和它混淆的 1～2 个英语单词（拼写或意思相近），用一句话说清区别，格式如「≠ proprietor（业主，-or 指人）：proprietary 是形容词，专有的」。没有明显易混词时，改为点出它的核心意思和最常见搭配。不超过 50 个汉字。
"example"：一个简短、具体、有画面的英文例句，优先用软件开发或日常工作场景，不超过 15 个词。
"translation"：例句的中文翻译。"""


def parse_leech(content, word):
    match = re.search(r'\{.*\}', re.sub(r'(?s)<think>.*?</think>', '', content), re.S)
    try:
        data = json.loads(match[0]) if match else {}
    except ValueError as exc:
        raise ValueError(f'LLM returned invalid JSON: {clip(content, 120)}') from exc
    contrast, example = clip(data.get('contrast'), 70), clip(data.get('example'), 140)
    if not contrast:
        raise ValueError(f'LLM returned no contrast hint: {clip(content, 120)}')
    esc = lambda value: html.escape(value, quote=False)
    if example:
        sentence = re.sub(r'(?i)\b(' + re.escape(word) + r'\w*)', r'<b>\1</b>', esc(example))
        example = (f'<div class="example"><div>{sentence}</div>'
                   f'<div class="translation">{esc(clip(data.get("translation"), 80))}</div></div>')
    return {'Contrast': esc(contrast) + example}


def leech_fields(word, gloss, config):
    return parse_leech(ask_llm(LEECH_PROMPT, word, gloss, config), word)


_leech_retry = {}


def coach_leeches(call, config, now, generate=leech_fields):
    """Anki tags a card `leech` after repeated lapses; add a look-alike contrast and a fresh example once."""
    scope = f'note:"{MODEL}"' + (f' OR deck:"{WORDLIST_DECK}"' if WORDLIST_DECK else '')
    ids = call('findNotes', query=f'({scope}) tag:leech -tag:{LEECH_HINT_TAG}') or []
    ids = [i for i in ids if _leech_retry.get(i, 0) <= now][:3]
    for note in call('notesInfo', notes=ids) if ids else []:
        if not note or not note.get('fields'):
            continue
        value = lambda name: html.unescape(re.sub(r'<[^>]+>', ' ', note['fields'].get(name, {}).get('value', '')))
        word = list_word(note['fields'].get('Word', {}).get('value', ''))
        try:
            fields = generate(word, clip(value('Definition') or value('Meaning'), 200), config)
        except Exception as exc:
            _leech_retry[note['noteId']] = now + 3600
            logging.warning('Leech hint deferred for note %s: %s', note['noteId'], exc)
            continue
        call('updateNoteFields', note={'id': note['noteId'], 'fields': fields})
        call('addTags', notes=[note['noteId']], tags=LEECH_HINT_TAG)
        logging.info('Added leech hint to note %s', note['noteId'])


def list_word(value):
    """The headword in a Word field: 'a, an' → a, o’clock → o'clock."""
    text = html.unescape(re.sub(r'<[^>]+>', ' ', value)).replace('’', "'")
    return ' '.join(text.split(',')[0].split()).lower()


_wordlist_retry = {}


def enrich_wordlist(call, config, now, fetch=dictionary_fields, generate=memory_fields, budget=WORDLIST_SECONDS):
    """Give word-list notes the lookup cards' dictionary entry and memory hints.

    Cards already in study go first, then new cards, then suspended ones (they may come back
    from the listening re-screen). findNotes lists by creation, which is also the new-card order.
    """
    started = time.monotonic()
    base = f'deck:"{WORDLIST_DECK}" -tag:{RICH_TAG} -tag:in-easydict'
    for query in (f'{base} -is:new -is:suspended', f'{base} -is:suspended', base):
        for note_id in call('findNotes', query=query) or []:
            if time.monotonic() - started > budget:
                return
            if _wordlist_retry.get(note_id, 0) > now:
                continue
            note = (call('notesInfo', notes=[note_id]) or [None])[0]
            if not note or not note.get('fields'):
                continue
            value = lambda name: note['fields'].get(name, {}).get('value', '')
            word = list_word(value('Word'))
            try:
                try:
                    fields = fetch(word)
                except ValueError as exc:
                    fields = {}  # Youdao has no entry; the list's own Meaning stays on the card.
                    logging.info('No dictionary entry for word-list note %s: %s', note_id, exc)
                if value('Hint'):
                    fields.pop('Definition', None)  # The card asks for one sense; keep the list's meaning.
                gloss = html.unescape(re.sub(r'<[^>]+>', ' ', value('Meaning')))
                memory = generate(word, clip(gloss, 200), config)
                memory.pop('lemma', None)
            except Exception as exc:
                _wordlist_retry[note_id] = now + 3600
                logging.warning('Word-list enrichment deferred for note %s: %s', note_id, exc)
                continue
            call('updateNoteFields', note={'id': note_id, 'fields': {**fields, **memory}})
            call('addTags', notes=[note_id], tags=RICH_TAG)
            logging.info('Enriched word-list note %s', note_id)


def find_note(call, word):
    ids = call('findNotes', query=f'note:"{MODEL}" Word:{word}')
    existing = call('notesInfo', notes=ids) if ids else []
    return next((n['noteId'] for n in existing
                 if n['fields']['Word']['value'].strip().lower() == word), None)


def merge(db, call, word, note_id, lemma):
    """Fold an inflected form (reserving) into its lemma (reserve)."""
    db.execute('INSERT OR REPLACE INTO aliases(word,lemma) VALUES (?,?)', (word, lemma))
    known = db.execute('SELECT note_id FROM words WHERE word=?', (lemma,)).fetchone()
    target = known[0] if known and known[0] else find_note(call, lemma)
    if target:
        # The lemma already has a card: drop the duplicate inflected card.
        call('deleteNotes', notes=[note_id])
    else:
        call('updateNoteFields', note={'id': note_id, 'fields': {'Word': lemma, 'Audio': '', 'Listen': ''}})
        target = note_id
    if known:
        db.execute('DELETE FROM words WHERE word=?', (word,))
        db.execute('UPDATE words SET note_id=? WHERE word=?', (target, lemma))
    else:
        db.execute('UPDATE words SET word=?, note_id=?, rich_json=NULL, enriched=0, retry_at=0, '
                   'audio_done=0, audio_retry_at=0, llm_done=0, llm_retry_at=0, tiered=0, tier_retry_at=0 WHERE word=?',
                   (lemma, target, word))
    logging.info('Merged %s into %s', word, lemma)


def memorize(db, now, config, call=None, generate=memory_fields):
    call = call or api
    rows = db.execute('SELECT word,note_id,meaning,rich_json FROM words WHERE note_id IS NOT NULL AND llm_done=0 AND llm_retry_at<=? LIMIT 3', (now,)).fetchall()
    for word, note_id, meaning, cached in rows:
        try:
            notes = call('notesInfo', notes=[note_id])
            if notes and notes[0] and notes[0].get('fields'):
                gloss = re.sub(r'<[^>]+>', ' ', (json.loads(cached) if cached else {}).get('Definition', '')) or meaning
                fields = generate(word, clip(html.unescape(gloss), 200), config)
                lemma = fields.pop('lemma')
                if lemma != word:
                    merge(db, call, word, note_id, lemma)
                    db.commit()
                    continue
                call('updateNoteFields', note={'id': note_id, 'fields': fields})
                logging.info('Added memory hints to note %s', note_id)
            db.execute('UPDATE words SET llm_done=1 WHERE word=?', (word,))
        except AnkiUnavailable:
            raise
        except Exception as exc:
            db.execute('UPDATE words SET llm_retry_at=? WHERE word=?', (now + 3600, word))
            logging.warning('Memory hints deferred for note %s: %s', note_id, exc)
        db.commit()


# Youdao's dictionary pronunciation (the one Easydict plays); 2 = American English.
YOUDAO_VOICE = 'https://dict.youdao.com/dictvoice?type=2&audio='
# Files this script synthesized with `say`; they are replaced once dictionary audio exists.
SPOKEN_AUDIO = re.compile(r'\[sound:easydict_[0-9a-f]{24}\.mp3\]')


def make_audio(word):
    """Prefer a dictionary recording; synthesize locally when Youdao has none."""
    if not WORD.fullmatch(word):
        raise ValueError('Invalid audio word')
    directory = ROOT / 'audio'
    directory.mkdir(parents=True, exist_ok=True)
    return youdao_audio(word, directory) or speak(word, directory)


def youdao_audio(word, directory):
    target = directory / f'easydict_yd_{hashlib.sha256(("youdao-us-v1:" + word).encode()).hexdigest()[:24]}.mp3'
    if target.exists() and target.stat().st_size > 1000:
        return target
    try:
        with urllib.request.urlopen(YOUDAO_VOICE + urllib.parse.quote(word), timeout=12) as response:
            kind, data = response.headers.get_content_type(), response.read()
    except urllib.error.HTTPError:
        return None  # Youdao answers words outside its dictionary with an error.
    except urllib.error.URLError as exc:
        raise RuntimeError(f'Youdao audio unreachable: {exc.reason}') from exc
    if kind != 'audio/mpeg' or len(data) < 1000:
        return None
    partial = target.with_suffix('.part')
    partial.write_bytes(data)
    partial.replace(target)
    return target


def speak(word, directory):
    """Synthesize once locally; cache a small, portable MP3 for AnkiWeb."""
    digest = hashlib.sha256((VOICE + '-mp3-v1:' + word).encode()).hexdigest()[:24]
    target = directory / f'easydict_{digest}.mp3'
    if target.exists() and target.stat().st_size > 100:
        return target
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        aiff = pathlib.Path(tmp) / 'speech.aiff'
        mp3 = pathlib.Path(tmp) / 'speech.mp3'
        if not FFMPEG:
            raise RuntimeError('ffmpeg is required to create MP3 audio')
        subprocess.run(['/usr/bin/say', '-v', VOICE, '-r', '165', '-o', str(aiff), word],
                       check=True, capture_output=True, timeout=30)
        subprocess.run([FFMPEG, '-nostdin', '-v', 'error', '-i', str(aiff),
                        '-ac', '1', '-ar', '22050', '-codec:a', 'libmp3lame', '-b:a', '48k',
                        '-threads', '1', str(mp3)], check=True, capture_output=True, timeout=30)
        if mp3.stat().st_size < 100:
            raise ValueError('Audio generation returned an empty file')
        mp3.replace(target)
    return target


def attach_audio(db, now, call=None, generate=make_audio):
    call = call or api
    rows = db.execute('SELECT word,note_id FROM words WHERE note_id IS NOT NULL AND audio_done=0 AND audio_retry_at<=? LIMIT 3', (now,)).fetchall()
    for word, note_id in rows:
        try:
            notes = call('notesInfo', notes=[note_id])
            if notes and notes[0] and notes[0].get('fields'):
                value = lambda name: notes[0]['fields'].get(name, {}).get('value', '')
                existing = value('Audio')
                if not existing or SPOKEN_AUDIO.fullmatch(existing):
                    path = generate(word)
                    filename = call('storeMediaFile', filename=path.name, path=str(path))
                    if not filename or any(c in filename for c in '[]\r\n'):
                        raise ValueError('Invalid stored media filename')
                    sound = f'[sound:{filename}]'
                    if sound != existing:
                        fields = {'Audio': sound}
                        if tier(word) == 'core' or value('Listen'):
                            fields['Listen'] = sound
                        call('updateNoteFields', note={'id': note_id, 'fields': fields})
            db.execute('UPDATE words SET audio_done=1 WHERE word=?', (word,))
        except AnkiUnavailable:
            raise
        except Exception as exc:
            db.execute('UPDATE words SET audio_retry_at=? WHERE word=?', (now + 3600, word))
            logging.warning('Audio deferred for note %s: %s', note_id, exc)
        db.commit()


def wordlist_notes(call, word):
    if not WORDLIST_DECK:
        return []
    return call('findNotes', query=f'deck:"{WORDLIST_DECK}" "Word:{word}"') or []


def classify(db, now, call=None):
    """Tag by frequency; park rare words until looked up again; keep one card per word."""
    call = call or api
    rows = db.execute('SELECT word,note_id,lookups FROM words WHERE note_id IS NOT NULL AND tiered=0 AND tier_retry_at<=? LIMIT 20', (now,)).fetchall()
    for word, note_id, lookups in rows:
        try:
            notes = call('notesInfo', notes=[note_id])
            if notes and notes[0] and notes[0].get('fields'):
                info, level, relooked = notes[0], tier(word), lookups >= 2
                listed = wordlist_notes(call, word)
                if listed and level == 'rare':
                    level = 'common'  # The curated list vouches for it.
                call('removeTags', notes=[note_id], tags=TIER_TAGS)
                call('addTags', notes=[note_id], tags='freq-' + level + (' relookup' if relooked else '')
                     + (' wordlist' if listed else ''))
                cards = info.get('cards') or []
                if level == 'rare' and cards:
                    if relooked:
                        call('unsuspend', cards=cards)
                    elif not any(card.get('interval', 0) >= MATURE_DAYS for card in call('cardsInfo', cards=cards)):
                        call('suspend', cards=cards)
                elif 'freq-rare' in info.get('tags', []) and cards:
                    call('unsuspend', cards=cards)
                if listed:
                    # This card has the lookup context and roots; retire the list's copy.
                    call('addTags', notes=listed, tags='in-easydict')
                    call('suspend', cards=call('findCards', query='nid:' + ','.join(map(str, listed))))
                value = lambda name: info['fields'].get(name, {}).get('value', '')
                if level == 'core' and value('Audio') and value('Listen') != value('Audio'):
                    call('updateNoteFields', note={'id': note_id, 'fields': {'Listen': value('Audio')}})
            db.execute('UPDATE words SET tiered=1 WHERE word=?', (word,))
        except AnkiUnavailable:
            raise
        except Exception as exc:
            db.execute('UPDATE words SET tier_retry_at=? WHERE word=?', (now + 3600, word))
            logging.warning('Frequency tier deferred for note %s: %s', note_id, exc)
        db.commit()


def connect(path):
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS words (word TEXT PRIMARY KEY, meaning TEXT NOT NULL, seen REAL NOT NULL, note_id INTEGER)')
    columns = {row[1] for row in db.execute('PRAGMA table_info(words)')}
    for name, definition in [('rich_json', 'TEXT'), ('enriched', 'INTEGER NOT NULL DEFAULT 0'), ('retry_at', 'REAL NOT NULL DEFAULT 0'), ('audio_done', 'INTEGER NOT NULL DEFAULT 0'), ('audio_retry_at', 'REAL NOT NULL DEFAULT 0'), ('llm_done', 'INTEGER NOT NULL DEFAULT 0'), ('llm_retry_at', 'REAL NOT NULL DEFAULT 0'), ('looked', 'REAL'), ('lookups', 'INTEGER NOT NULL DEFAULT 1'), ('tiered', 'INTEGER NOT NULL DEFAULT 0'), ('tier_retry_at', 'REAL NOT NULL DEFAULT 0')]:
        if name not in columns:
            db.execute(f'ALTER TABLE words ADD COLUMN {name} {definition}')
    # Rows from before lookup tracking: their import time stands in for the last lookup.
    db.execute('UPDATE words SET looked=seen WHERE looked IS NULL')
    db.execute('CREATE TABLE IF NOT EXISTS aliases (word TEXT PRIMARY KEY, lemma TEXT NOT NULL)')
    if db.execute('PRAGMA user_version').fetchone()[0] < 3:
        # Bump when render_dictionary output changes; cached entries are refetched once.
        db.execute('UPDATE words SET rich_json=NULL, enriched=0, retry_at=0')
        db.execute('PRAGMA user_version=3')
    if db.execute('PRAGMA user_version').fetchone()[0] < 4:
        # Swap synthesized audio for Youdao's dictionary pronunciation once.
        db.execute('UPDATE words SET audio_done=0, audio_retry_at=0')
        db.execute('PRAGMA user_version=4')
    db.execute('CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    db.commit()
    return db


def read_history():
    raw = subprocess.run(['/usr/bin/defaults', 'read', 'com.izual.Easydict',
                          'EZConfiguration_kQueryHistory'], capture_output=True, timeout=5)
    if raw.returncode:
        raise RuntimeError('Easydict history unavailable: preference "EZConfiguration_kQueryHistory" '
                           f'not readable ({raw.stderr.decode(errors="replace").strip()})')
    xml = subprocess.run(['/usr/bin/plutil', '-convert', 'xml1', '-o', '-', '--', '-'],
                         input=raw.stdout, capture_output=True, check=True, timeout=5).stdout
    try:
        records = [json.loads(item) for item in plistlib.loads(xml)]
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f'Easydict history format changed: entries are not JSON strings ({exc})') from exc
    expected = {'queryText', 'queryFromLanguage', 'translatedResult'}
    if records and not any(isinstance(r, dict) and expected <= set(r) for r in records):
        found = sorted(records[0]) if isinstance(records[0], dict) else type(records[0]).__name__
        raise RuntimeError(f'Easydict history format changed: expected {sorted(expected)}, found {found}')
    return records


def lookup_time(record):
    try:
        return float(record['timestamp']) + APPLE_EPOCH
    except (KeyError, TypeError, ValueError):
        return None


def collect(db, records, now):
    # Easydict keeps one entry per query and refreshes its timestamp, so a newer
    # timestamp than the last counted lookup (by over an hour) is a repeat lookup.
    for record in sorted(records, key=lambda r: lookup_time(r) or 0):
        word = record.get('queryText', '').strip().replace('’', "'").lower()
        if record.get('queryFromLanguage') != 'English' or not WORD.fullmatch(word):
            continue
        at = lookup_time(record)
        alias = db.execute('SELECT lemma FROM aliases WHERE word=?', (word,)).fetchone()
        word = alias[0] if alias else word
        meaning = (record.get('translatedResult') or '').strip()
        if not re.search(r'[\u3400-\u9fff]', meaning):
            meaning = ''
        old = db.execute('SELECT meaning, looked FROM words WHERE word=?', (word,)).fetchone()
        if old is None:
            if not alias:
                db.execute('INSERT INTO words (word,meaning,seen,note_id,looked) VALUES (?, ?, ?, NULL, ?)',
                           (word, meaning, now, at or now))
            continue
        if at and at > (old[1] or 0) + RELOOKUP_SECONDS:
            db.execute('UPDATE words SET looked=?, lookups=lookups+1, tiered=0, tier_retry_at=0 WHERE word=?', (at, word))
        if meaning and not old[0] and not alias:
            db.execute('UPDATE words SET meaning=?, seen=? WHERE word=?', (meaning, now, word))
    db.commit()


class AnkiUnavailable(ConnectionError):
    """Anki closed or restarted; keep queued work eligible for the next scan."""


def api(action, **params):
    payload = json.dumps({'action': action, 'version': 6, 'params': params}).encode()
    request = urllib.request.Request('http://127.0.0.1:8765', data=payload,
                                     headers={'Content-Type': 'application/json'})
    # Never route local vocabulary through an HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as result:
            response = json.load(result)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise AnkiUnavailable(str(exc)) from exc
    if response.get('error'):
        raise RuntimeError(response['error'])
    return response['result']


_reported = {}


def report(topic, problem):
    """Log a persistent dependency problem when it appears, changes, or clears."""
    if _reported.get(topic) == problem:
        return
    if problem:
        logging.warning('%s', problem)
    elif topic in _reported:
        logging.info('%s recovered', topic)
    _reported[topic] = problem


def sync(db, now, call=api, config=llm_config):
    config = config()
    report('LLM settings', None if config else
           'Memory hints disabled: Easydict DeepSeek settings (EZDeepSeekEndPointKey, '
           'EZDeepSeekAPIKey, EZDeepSeekModelKey) not found and EASYDICT_ANKI_LLM_* not set')
    report('Word frequency list', None if RANKS else
           f'Frequency tiers disabled: {FREQUENCY_FILE} missing or empty; rerun python3 install.py')
    pending = db.execute('SELECT word, meaning FROM words WHERE note_id IS NULL AND meaning != ? AND seen <= ?', ('', now - 15)).fetchall()
    needs_enrichment = db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND enriched=0 AND retry_at<=? LIMIT 1', (now,)).fetchone()
    needs_audio = db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND audio_done=0 AND audio_retry_at<=? LIMIT 1', (now,)).fetchone()
    needs_memory = config and db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND llm_done=0 AND llm_retry_at<=? LIMIT 1', (now,)).fetchone()
    needs_tier = RANKS and db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND tiered=0 AND tier_retry_at<=? LIMIT 1', (now,)).fetchone()
    if not pending and not needs_enrichment and not needs_audio and not needs_memory and not needs_tier:
        return 0
    if call('getActiveProfile') != PROFILE:
        raise RuntimeError(f'Waiting for Anki profile {PROFILE}')
    call('createDeck', deck=DECK)
    if MODEL not in call('modelNames'):
        call('createModel', modelName=MODEL, inOrderFields=['Word', 'Meaning'],
             css='.card { font-family: -apple-system, Arial; font-size: 28px; text-align: center; } .meaning { font-size: 23px; line-height: 1.6; }',
             cardTemplates=[{'Name': '英文 → 中文', 'Front': '{{Word}}',
                             'Back': '{{FrontSide}}<hr id="answer"><div class="meaning">{{Meaning}}</div>'}])
        setup_model(call)
    elif (set(RICH_FIELDS) - set(call('modelFieldNames', modelName=MODEL))
          or STYLE_VERSION not in (call('modelStyling', modelName=MODEL) or {}).get('css', '')):
        setup_model(call)
        logging.info('Updated card style to %s', STYLE_VERSION)
    count = 0
    for word, meaning in pending:
        note_id = find_note(call, word)
        if not note_id:
            note_id = call('addNote', note={'deckName': DECK, 'modelName': MODEL,
                'fields': {'Word': html.escape(word, quote=False), 'Meaning': html.escape(meaning).replace('\n', '<br>')},
                'options': {'allowDuplicate': False}, 'tags': ['Easydict', 'auto-import']})
            if not note_id:
                raise RuntimeError('Anki returned no note id')
            count += 1
        db.execute('UPDATE words SET note_id=? WHERE word=?', (note_id, word))
        db.commit()
    # Scan history every five minutes, but finish ready work in this scan.
    # Each batch remains sequential; failed items get a retry time and leave it.
    while db.execute("""SELECT 1 FROM words WHERE note_id IS NOT NULL AND
            ((audio_done=0 AND audio_retry_at<=?) OR (enriched=0 AND retry_at<=?)
             OR (? AND llm_done=0 AND llm_retry_at<=?) OR (? AND tiered=0 AND tier_retry_at<=?))
            LIMIT 1""", (now, now, bool(config), now, bool(RANKS), now)).fetchone():
        attach_audio(db, now, call)
        enrich(db, now, call)
        if config:
            memorize(db, now, config, call)
        if RANKS:
            classify(db, now, call)
        time.sleep(0.3)
    return count


def show_alert(message):
    """A dismissible macOS alert that can open Anki; does not block the sync loop."""
    quoted = '"' + message.replace('\\', '\\\\').replace('"', '\\"') + '"'
    script = (f'set answer to display alert "背单词" message {quoted} '
              'buttons {"稍后", "打开 Anki"} default button 2 giving up after 1800\n'
              'if button returned of answer is "打开 Anki" then do shell script "open -a Anki"')
    subprocess.Popen(['/usr/bin/osascript', '-e', script],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def remind(db, now, call=api, alert=show_alert):
    """Once a day after REMIND_AT, say how many cards are left (or that Anki is closed)."""
    if not REMIND_AT:
        return
    local = time.localtime(now)
    if time.strftime('%H:%M', local) < REMIND_AT:
        return
    today = time.strftime('%Y-%m-%d', local)
    if db.execute("SELECT value FROM state WHERE key='reminded'").fetchone() == (today,):
        return
    try:
        stats = next(iter((call('getDeckStats', decks=[STUDY_DECK]) or {}).values()), None)
    except AnkiUnavailable:
        stats = None
    if stats is None:
        message = '今天的单词背了吗？打开 Anki 看看。'
    else:
        reviews = stats.get('review_count', 0) + stats.get('learn_count', 0)
        fresh = stats.get('new_count', 0)
        message = f'今天还有 {reviews + fresh} 张卡没背（复习 {reviews}，新卡 {fresh}）。' if reviews + fresh else ''
    if message:
        alert(message)
        logging.info('Study reminder shown: %s', message)
    db.execute("INSERT OR REPLACE INTO state(key,value) VALUES ('reminded',?)", (today,))
    db.commit()


def tend(db, now, call=api, config=llm_config):
    """Work that does not wait for new lookups: reminder, word-list cards, leech hints."""
    remind(db, now, call)
    settings = config()
    try:
        if call('getActiveProfile') != PROFILE:
            return
        if WORDLIST_DECK:
            style_wordlist(call)
        if settings:
            coach_leeches(call, settings, now)
            if WORDLIST_DECK:
                enrich_wordlist(call, settings, now)
    except AnkiUnavailable:
        pass  # Anki is closed; try again on the next scan.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    lock = (ROOT / 'sync.lock').open('w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    logging.basicConfig(filename=ROOT / 'sync.log', level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    db = connect(ROOT / 'queue.sqlite3')
    last_error = None
    while True:
        try:
            now = time.time()
            collect(db, read_history(), now)
            count = sync(db, now)
            if count:
                logging.info('Imported %d notes', count)
            if last_error:
                logging.info('Connection recovered')
            last_error = None
        except Exception as exc:
            error = str(exc)
            if error != last_error:
                logging.warning('%s', error)
                last_error = error
        try:
            # Runs even when the scan above failed, e.g. with Anki closed.
            tend(db, time.time())
            report('Background card work', None)
        except Exception as exc:
            report('Background card work', f'Reminder, word-list or leech work failed: {exc}')
        if args.once:
            break
        time.sleep(POLL_SECONDS)


if __name__ == '__main__':
    main()
