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
               'Family', 'Roots', 'Mnemonic', 'Listen', 'Contrast',
               'CoreGloss', 'Collocations', 'BetterExample', 'ExampleAudio']
WORD = re.compile(r"[a-z]+(?:[-'][a-z]+)*")
PHRASE = re.compile(r"[a-z]+(?:[-'][a-z]+)*(?: [a-z]+(?:[-'][a-z]+)*){1,2}")
# Ranks 1..10000 from wordfreq; see THIRD_PARTY.md.
FREQUENCY_FILE = pathlib.Path(__file__).with_name('word_frequency.txt')
CORE_RANK, COMMON_RANK = 5000, 10000
TIER_TAGS = 'freq-core freq-common freq-rare relookup wordlist phrase'
MATURE_DAYS = 21
LEECH_HINT_TAG = 'leech-hint'
RICH_TAG = 'easydict-rich'  # Word-list notes that already carry the dictionary entry and hints.
V7_TAG = 'card-v8'  # Notes carrying POS-grouped CoreGloss, clean Related synonyms, Collocations, and BetterExample.
LEGACY_V7_TAG = 'card-v7'
AZURE_TAG = 'audio-az2'  # Notes upgraded to padded Azure Neural TTS (Multilingual words + DragonHD sentences).
LEGACY_AZURE_TAG = 'audio-az'
WORDLIST_LOOKAHEAD = 100  # Keep at most this many upcoming new word-list cards pre-enriched ahead of study.
DEFAULT_AZURE_VOICES = [
    'en-US-Andrew:DragonHDLatestNeural',
    'en-US-Ava:DragonHDLatestNeural',
    'en-US-Brian:DragonHDLatestNeural',
    'en-US-Emma:DragonHDLatestNeural',
]
WORDLIST_SECONDS = 120  # Per scan, so new lookups are not held up by background backfill.
HELD_CHECK_SECONDS = 5  # How often to look for a gap between reviews while finished notes wait to be written.
RELOOKUP_SECONDS = 3600
APPLE_EPOCH = 978307200  # Easydict timestamps count seconds from 2001-01-01.
# Bump when CSS or templates change; existing note types are refreshed once.
STYLE_VERSION = 'easydict-card-v13'
CSS = '''/* ''' + STYLE_VERSION + ''' */
* { box-sizing: border-box; }
.card {
  --paper: #faf9f6;
  --ink: #242f2b;
  --muted: #64736b;
  --accent: #35685f;
  --rule: #d8dfd9;
  --wash: #eef3ee;
  --warn: #b45309;
  --warn-wash: #fdf4ea;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
  font-size: 16px;
  line-height: 1.6;
  text-align: left;
  color: var(--ink);
  background: var(--paper);
  margin: 0;
  padding: 12px 24px 32px;
  -webkit-font-smoothing: antialiased;
}
.entry { max-width: 680px; width: 100%; margin: 0 auto; overflow-wrap: anywhere; }
.head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
}
.word {
  font-family: Georgia, "Times New Roman", serif;
  font-size: clamp(28px, 4.5vw, 34px);
  font-weight: 500;
  line-height: 1.15;
  letter-spacing: -0.02em;
}
.head-audio { display: inline-flex; align-items: center; align-self: center; }
.phonetic { color: var(--muted); font-size: 14px; line-height: 1.5; }
.phonetic span { display: inline-block; margin-right: 10px; }
/* Legacy notes store UK then US phonetics; keep only the primary US pronunciation. */
.phonetic span:first-child:not(:only-child) { display: none; }
.usage-tag {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid var(--rule);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
.listen-front { text-align: center; padding: 36px 0 12px; }
.listen-stage { display: flex; flex-direction: column; align-items: center; gap: 12px; }
.listen-btn .replay-button {
  display: inline-flex; align-items: center; justify-content: center;
  width: 78px; height: 78px; margin: 0; padding: 0;
  border-radius: 50%; background: var(--wash);
  border: 1.5px solid var(--accent);
  box-shadow: 0 4px 16px rgba(53, 104, 95, 0.14);
  transition: transform 0.15s ease, box-shadow 0.15s ease;
}
.listen-btn .replay-button:hover { transform: scale(1.04); box-shadow: 0 6px 20px rgba(53, 104, 95, 0.22); }
.listen-btn .replay-button svg { width: 34px; height: 34px; }
.listen-btn .replay-button svg circle { fill: transparent; stroke: none; }
.listen-btn .replay-button svg path { fill: var(--accent); }
.listen-cue { color: var(--ink); font-size: 16px; font-weight: 500; margin-top: 2px; }
.listen-hint {
  display: inline-block; padding: 2px 10px; border-radius: 999px;
  background: var(--wash); color: var(--accent); font-size: 13px;
}
.listen-key { color: var(--muted); font-size: 12px; opacity: 0.8; }
#answer { border: 0; border-top: 1px solid var(--rule); margin: 12px 0 16px; }
.core-gloss { margin: 0 0 14px; }
.gloss-sense { margin: 3px 0; line-height: 1.45; }
.gloss-sense .pos { font-size: 14px; font-weight: 600; min-width: 2.2em; }
.gloss-sense .gloss-zh { display: inline; font-size: 19px; font-weight: 600; color: var(--ink); }
.gloss-zh { font-size: 20px; font-weight: 600; line-height: 1.4; color: var(--ink); }
.gloss-en { font-size: 13.5px; color: var(--muted); margin-top: 5px; font-style: italic; }
.collocations { display: flex; flex-wrap: wrap; gap: 6px 8px; margin: 0 0 16px; }
.colloc {
  display: inline-block; padding: 2px 10px; border-radius: 6px;
  border: 1px solid var(--rule); background: transparent;
  font-size: 13.5px; line-height: 1.55;
}
.colloc b { color: var(--accent); font-weight: 600; }
.colloc-zh { color: var(--muted); margin-left: 5px; font-size: 12.5px; }
.better-example {
  margin: 0 0 16px;
  padding: 2px 0 2px 13px;
  border-left: 2.5px solid var(--accent);
}
.better-example .example { margin: 0; font-size: 15.5px; line-height: 1.55; }
.better-example .example + .example { margin-top: 8px; }
.ex-line { display: block; }
.ex-text { display: inline; }
.card button.ex-play, .card .ex-play {
  -webkit-appearance: none !important;
  appearance: none !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  vertical-align: -5px !important;
  width: 26px !important;
  height: 26px !important;
  min-width: 0 !important;
  min-height: 0 !important;
  margin: 0 0 0 8px !important;
  padding: 0 !important;
  border-radius: 50% !important;
  border: 1px solid var(--accent) !important;
  background: var(--wash) !important;
  color: var(--accent) !important;
  box-shadow: none !important;
  cursor: pointer !important;
  transition: transform 0.15s ease, background-color 0.15s ease !important;
}
.card button.ex-play:hover, .card .ex-play:hover {
  transform: scale(1.08) !important;
  background: var(--rule) !important;
}
.card button.ex-play.playing, .card .ex-play.playing {
  background: var(--accent) !important;
  color: var(--paper) !important;
}
.card .ex-play svg {
  width: 13px !important;
  height: 13px !important;
  display: block !important;
  margin-left: 1px !important;
  fill: var(--accent) !important;
}
.card .ex-play svg path { fill: var(--accent) !important; }
.card .ex-play.playing svg, .card .ex-play.playing svg path { fill: var(--paper) !important; }
.sense { margin: 4px 0; font-size: 14.5px; }
.pos { display: inline-block; font-size: 13px; color: var(--accent); font-style: italic; margin-right: 6px; }
summary { color: var(--muted); font-size: 12.5px; font-weight: 600; letter-spacing: 0.02em; }
.example { margin: 0 0 8px; font-size: 15px; }
.example b { color: var(--accent); font-weight: 650; }
.translation { color: var(--muted); font-size: 13.5px; margin-top: 2px; }
.contrast {
  margin: 0 0 14px; padding: 8px 12px; border-left: 3px solid var(--warn);
  background: var(--warn-wash); border-radius: 0 6px 6px 0; font-size: 14.5px; line-height: 1.6;
}
.contrast .label { color: var(--warn); }
.contrast .example { margin: 4px 0 0; font-size: 14px; }
.memory {
  margin: 0 0 14px;
  padding: 9px 13px;
  background: var(--wash);
  border-radius: 8px;
  color: var(--muted);
  font-size: 13.5px;
  line-height: 1.65;
}
.memory div + div { margin-top: 3px; }
.memory, .ref-grid, .ref-collapsed { opacity: 0.78; transition: opacity 0.15s ease; }
.memory:hover, .ref-grid:hover, .ref-collapsed:hover { opacity: 1; }
.label { display: inline-block; min-width: 2.6em; color: var(--accent); font-size: 12px; font-weight: 600; }
.ref-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px 24px;
  padding-top: 12px;
  border-top: 1px solid var(--rule);
}
.ref-grid:empty { display: none; }
.ref-open { border-top: 0; margin-top: 0; }
.ref-collapsed { margin-top: 10px; }
.ref-collapsed:empty { display: none; }
.extra { border-top: 1px solid var(--rule); margin-top: 0; }
.ref-open.extra { border-top: 0; }
.forms, .related, .family { font-size: 13px; line-height: 1.7; margin: 4px 0 8px; color: var(--ink); }
.forms .translation, .family .translation, .related .translation { display: inline; font-size: 12.5px; }
.syn-item { margin: 2px 0; }
.syn-mark { display: inline-block; width: 1.2em; color: var(--accent); font-weight: 600; }
.syn-item b { font-weight: 600; color: var(--ink); }
.dict-examples { margin-top: 8px; }
summary { padding: 6px 0 2px; cursor: pointer; }
summary:hover { color: var(--accent); }
.source { font-size: 12px; color: var(--muted); margin-top: 14px; opacity: 0.8; }
a { color: var(--accent); text-underline-offset: 4px; }
.source a { color: inherit; }
.replay-button { display: inline-flex; vertical-align: middle; margin: 0; padding: 3px; }
.replay-button svg { width: 24px; height: 24px; }
.replay-button svg circle { fill: var(--wash); stroke: var(--rule); }
.replay-button svg path { fill: var(--accent); }
.replay-button:hover svg circle { stroke: var(--accent); }
a:focus-visible, summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: 4px; }
::selection { background: #cde4da; color: #152e27; }
.nightMode.card, .night_mode.card {
  --paper: #202724;
  --ink: #e8ede9;
  --muted: #a9b8af;
  --accent: #a2d2bf;
  --rule: #3a4941;
  --wash: #27322c;
  --warn: #f0a45d;
  --warn-wash: #302820;
}
@media (max-width: 520px) {
  .card { padding: 10px 16px 26px; font-size: 15.5px; }
  .gloss-zh { font-size: 18px; }
  .ref-grid { grid-template-columns: 1fr; gap: 6px; }
}
'''
FRONT = ('<div class="entry"><div class="head">'
         '<span class="word">{{Word}}</span>'
         '{{#Audio}}<span class="head-audio">{{Audio}}</span>{{/Audio}}'
         '{{#Phonetic}}<span class="phonetic">{{Phonetic}}</span>{{/Phonetic}}'
         '</div></div>')
DETAILS = '''<div class="entry"><hr id="answer">
{{#Contrast}}<div class="contrast"><span class="label">辨析</span>{{Contrast}}</div>{{/Contrast}}
{{#CoreGloss}}<div class="core-gloss">{{CoreGloss}}</div>{{/CoreGloss}}
{{^CoreGloss}}{{#Definition}}<div class="definitions">{{Definition}}</div>{{/Definition}}
{{^Definition}}<div class="definitions">{{Meaning}}</div>{{/Definition}}{{/CoreGloss}}
{{#Collocations}}<div class="collocations">{{Collocations}}</div>{{/Collocations}}
{{#BetterExample}}<div class="better-example">{{BetterExample}}</div>{{/BetterExample}}
{{^BetterExample}}{{#Examples}}<div class="better-example">{{Examples}}</div>{{/Examples}}{{/BetterExample}}
{{#Roots}}<div class="memory"><div><span class="label">词根</span>{{Roots}}</div>{{#Mnemonic}}<div><span class="label">助记</span>{{Mnemonic}}</div>{{/Mnemonic}}</div>{{/Roots}}
{{^Roots}}{{#Mnemonic}}<div class="memory"><div><span class="label">助记</span>{{Mnemonic}}</div></div>{{/Mnemonic}}{{/Roots}}
<div class="ref-grid">{{#Family}}<details class="extra ref-open" open><summary>同根词</summary><div class="family">{{Family}}</div></details>{{/Family}}{{#Related}}<details class="extra ref-open" open><summary>近义词</summary><div class="related">{{Related}}</div></details>{{/Related}}</div>
<div class="ref-collapsed">{{#CoreGloss}}{{#Definition}}<details class="extra"><summary>词典详释</summary><div class="definitions">{{Definition}}</div>{{#Examples}}<div class="dict-examples">{{Examples}}</div>{{/Examples}}</details>{{/Definition}}{{/CoreGloss}}{{#Forms}}<details class="extra"><summary>词形变化</summary><div class="forms">{{Forms}}</div></details>{{/Forms}}</div>
{{#Source}}<div class="source">{{Source}}</div>{{/Source}}</div><script>(function(){function play(b){b.blur();var a=b.nextElementSibling;if(!a)return;if(window._ezExCur&&window._ezExCur!==a){window._ezExCur.pause();}window._ezExCur=a;a.currentTime=0;b.classList.add('playing');var done=function(){b.classList.remove('playing');if(window._ezExCur===a)window._ezExCur=null;};a.onended=a.onerror=a.onpause=done;a.play().catch(done);}document.querySelectorAll('.ex-play').forEach(function(b){b.title='点击或按 G 朗读例句';b.onmousedown=function(e){e.stopPropagation();};b.onclick=function(e){e.stopPropagation();play(b);};});if(window._ezExKey)document.removeEventListener('keydown',window._ezExKey);window._ezExKey=function(e){if(e.metaKey||e.ctrlKey||e.altKey||e.isComposing||e.repeat)return;if(e.key!=='g'&&e.key!=='G')return;var t=e.target;if(t&&(t.isContentEditable||/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)))return;var b=document.querySelector('.ex-play');if(!b)return;e.preventDefault();b.click();};document.addEventListener('keydown',window._ezExKey);})();</script>'''
# Render FRONT explicitly instead of {{FrontSide}} so Show Answer replays the word audio once (and never plays example audio).
BACK = FRONT + DETAILS
# Generated only for notes whose Listen field holds audio (core-frequency words).
LISTEN_FRONT = ('{{#Listen}}<div class="entry listen-front"><div class="listen-stage">'
                '<div class="listen-btn">{{Listen}}</div>'
                '<div class="listen-cue">听音，回想词义</div>'
                '<div class="listen-key">按 R 重播</div></div></div>{{/Listen}}')
LISTEN_BACK = FRONT + DETAILS
TEMPLATES = {'英文 → 中文': {'Front': FRONT, 'Back': BACK},
             '听音 → 中文': {'Front': LISTEN_FRONT, 'Back': LISTEN_BACK}}
WORDLIST_FIELDS = {'Word', 'Meaning', 'Audio'}
# Added to the word-list note type so its back can show DETAILS and AudioOnly splits sight vs ear cards.
WORDLIST_RICH_FIELDS = ['Phonetic', 'Definition', 'Examples', 'Forms', 'Family', 'Related', 'Source',
                        'Roots', 'Mnemonic', 'Contrast',
                        'CoreGloss', 'Collocations', 'BetterExample', 'ExampleAudio', 'AudioOnly']


def wordlist_templates(fields):
    """Split word-list cards by AudioOnly: ear-blind (`aural`) words get audio-only fronts;
    brand-new unknown words get bimodal (word + audio) fronts to avoid phonetic overload.
    Back explicitly renders the word header with {{Audio}} so Show Answer replays the word once.
    """
    optional = lambda name, markup: markup if name in fields else ''
    hint = optional('Hint', '{{#Hint}}<span class="usage-tag">{{Hint}}</span>{{/Hint}}')
    listen_hint = optional('Hint', '{{#Hint}}<div class="listen-hint">{{Hint}}</div>{{/Hint}}')
    usage = optional('Usage', '{{#Usage}}<span class="usage-tag">{{Usage}}</span>{{/Usage}}')
    front = (
        '{{#AudioOnly}}{{#Audio}}<div class="entry listen-front"><div class="listen-stage">'
        '<div class="listen-btn">{{Audio}}</div><div class="listen-cue">听音，回想词义</div>'
        + listen_hint + '<div class="listen-key">按 R 重播</div></div></div>{{/Audio}}'
        '{{^Audio}}<div class="entry"><div class="head"><span class="word">{{Word}}</span></div></div>{{/Audio}}{{/AudioOnly}}'
        '{{^AudioOnly}}<div class="entry"><div class="head">'
        '<span class="word">{{Word}}</span>'
        '{{#Audio}}<span class="head-audio">{{Audio}}</span>{{/Audio}}'
        '{{#Phonetic}}<span class="phonetic">{{Phonetic}}</span>{{/Phonetic}}'
        + hint + '</div></div>{{/AudioOnly}}'
    )
    back = (
        '<div class="entry"><div class="head">'
        '<span class="word">{{Word}}</span>'
        '{{#Audio}}<span class="head-audio">{{Audio}}</span>{{/Audio}}'
        '{{#Phonetic}}<span class="phonetic">{{Phonetic}}</span>{{/Phonetic}}'
        + usage + '</div></div>' + DETAILS
    )
    return {'Front': front, 'Back': back}


def is_phrase(text):
    return ' ' in text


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
    if entry.get('usphone'):
        phonetic = f'<span>美 /{esc(entry["usphone"])}/</span>'
    elif entry.get('ukphone'):
        phonetic = f'<span>英 /{esc(entry["ukphone"])}/</span>'
    else:
        phonetic = ''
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


def ensure_model_style(call):
    """Refresh the lookup note type when fields or STYLE_VERSION advance."""
    if MODEL not in (call('modelNames') or []):
        return
    if (set(RICH_FIELDS) - set(call('modelFieldNames', modelName=MODEL))
            or STYLE_VERSION not in (call('modelStyling', modelName=MODEL) or {}).get('css', '')):
        setup_model(call)
        logging.info('Updated card style to %s', STYLE_VERSION)


def sync_wordlist_aural(call):
    """Ensure ear-screened (`aural`) word-list notes have AudioOnly=1 so they stay audio-only."""
    ids = call('findNotes', query=f'deck:"{WORDLIST_DECK}" tag:aural -AudioOnly:1') or []
    for note_id in ids:
        call('updateNoteFields', note={'id': note_id, 'fields': {'AudioOnly': '1'}})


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
            try:
                fields = json.loads(cached) if cached else fetch(word)
            except ValueError as exc:
                if is_phrase(word):
                    db.execute('UPDATE words SET enriched=1 WHERE word=?', (word,))
                    db.commit()
                    logging.info('No dictionary entry for phrase note %s: %s', note_id, exc)
                    continue
                raise
            db.execute('UPDATE words SET rich_json=? WHERE word=?', (json.dumps(fields, ensure_ascii=False), word))
            db.commit()
            # Never overwrite clean LLM synonyms if memorize() already succeeded before a delayed Youdao retry.
            update_fields = dict(fields)
            existing_tags = set(notes[0].get('tags') or [])
            if V7_TAG in existing_tags or notes[0]['fields'].get('CoreGloss', {}).get('value', '').strip():
                update_fields.pop('Related', None)
            call('updateNoteFields', note={'id': note_id, 'fields': update_fields})
            db.execute('UPDATE words SET enriched=1 WHERE word=?', (word,))
            logging.info('Enriched note %s', note_id)
        except AnkiUnavailable:
            raise
        except Exception as exc:
            db.execute('UPDATE words SET retry_at=? WHERE word=?', (now + 3600, word))
            logging.warning('Dictionary enrichment deferred for note %s: %s', note_id, exc)
        db.commit()


MEMORY_PROMPT = """你为中文母语、注意力容易分散的英语学习者制作高信噪比单词或短语卡。只输出一个 JSON 对象，不要代码块，包含以下键：
"lemma"：如果是单个英文词且仅是屈折变化（复数、第三人称单数、-ing、过去式、过去分词、比较级、最高级）且自身无独立常用词义，填原形小写；短语或有独立常用词义的词填输入本身小写。
"senses"：数组，按词性列出该词所有真正高频的现代中文义项（涵盖日常、职场与科技常见义，砍掉古义、人名与冷门义；若给了限定义项，只写对应那 1 条）。每项为 {"pos": "n./v./adj./adv./prep./phrase 等", "zh": "该词性下 2～4 个最常用中文义，用「；」分隔"}，最多 3 个词性。
"core_en"：用最简单的基础英语写一句核心解释，不超过 14 个词。
"collocations"：数组，2～3 个最常用自然搭配，每项为 {"en": "英文搭配", "zh": "简短中文"}（短语给 1～2 个常见用法）。
"example"：一条自然、具体、不超过 14 个词的英文例句，除目标词/短语外尽量用基础常见词，优先软件开发或日常工作生活场景。
"translation"：该例句的简短中文翻译。
"synonyms"：数组，2～3 个常用、实用、值得认识的近义词或反义词（严禁生僻词），每项为 {"word": "英文词", "zh": "2～6字中文区别", "kind": "≈ 或 ≠"}；没有合适常用词时返回空数组 []。
"roots"：仅当该词可拆成有帮助的常见英语构词部件（常见前后缀、英语词干或复合词，如「re-(回) + serve(保存) → 留着备用」「mis-(错) + align(对齐) + -ed → 未对齐的」），或短语可按英语字面直接推导引申义时填写，不超过 40 个汉字。若不可拆分，或只能追溯到拉丁语/希腊语/古法语/古英语/古诺斯语等非英语古词源，必须直接填空字符串 ""，不要写“不可拆分”或任何“源自/来自拉丁语、法语、希腊语”等科普文字。
"mnemonic"：仅当能用具体画面或生活/工作场景自然连起词形与核心词义时写一句（不超过 30 个汉字）；严禁生硬中式谐音梗（如音译胡编），不够自然必须留空字符串 ""。"""

PHRASE_PROMPT = """判断下面这条用户查过的 2～3 词英文表达是否值得做成英语学习卡片。只输出一个 JSON 对象，不要代码块：
"useful"：布尔值。仅当它是常见且有学习价值的动词短语、习语或固定搭配（如 figure out、back at it、in the long run、rule of thumb）时为 true；如果是代码片段、专有名词、残缺句段或随手划错的词串（如 participant user as）则为 false。
"canonical"：如果 useful 为 true，给出小写标准形式（否则留空字符串）。"""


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


def highlight_target(sentence_html, target):
    if is_phrase(target):
        parts = [re.escape(p) + r'\w*' for p in target.split()]
        pattern = r'(?i)\b(' + r'\s+'.join(parts) + r')'
    else:
        pattern = r'(?i)\b(' + re.escape(target) + r'\w*)'
    return re.sub(pattern, r'<b>\1</b>', sentence_html)


def parse_json_object(content):
    match = re.search(r'\{.*\}', re.sub(r'(?s)<think>.*?</think>', '', content), re.S)
    try:
        return json.loads(match[0]) if match else {}
    except ValueError as exc:
        raise ValueError(f'LLM returned invalid JSON: {clip(content, 120)}') from exc


UNSPLITTABLE_RE = re.compile(r'不可拆分|无法拆分|不能拆分|无词根|无法拆解|不可拆解|无可拆分')
FOREIGN_ETYM_RE = re.compile(
    r'拉丁|希腊|法语|古英语|中古英语|古诺斯|日耳曼|法兰克|意大利语|德语|荷兰语|西班牙语|阿拉伯语|梵语|北欧|源自|来自|[āēīōūăĕĭŏŭǣœ]'
)


def clean_roots(text):
    """Keep only helpful English morphological breakdowns; drop unsplittable or foreign-etymology trivia."""
    text = clip(text, 60)
    if not text or UNSPLITTABLE_RE.search(text):
        return ''
    # Strip side-note etymology clauses inside/after a useful '+' breakdown.
    if '+' in text:
        text = re.sub(r'[;；]\s*(?:源自|来自)[^;；]*$', '', text).strip()
        text = re.sub(r'[,，]\s*(?:源自|来自)?\s*(?:拉丁|希腊|古?法|古?英|中古|古诺斯|日耳曼)[^)）]*', '', text).strip()
    if FOREIGN_ETYM_RE.search(text):
        return ''
    return clip(text, 60)


HOMOPHONE_RE = re.compile(r'音似|音近|谐音|读似|读音像|听起来像')


def clean_mnemonic(text):
    """Drop forced Chinese homophone puns; keep only vivid scene/logic mnemonics."""
    text = clip(text, 45)
    return '' if (not text or HOMOPHONE_RE.search(text)) else text


def parse_memory(content, word):
    data = parse_json_object(content)
    roots, mnemonic = clean_roots(data.get('roots')), clean_mnemonic(data.get('mnemonic'))
    core_zh, core_en = clip(data.get('core_zh'), 40), clip(data.get('core_en'), 100)
    esc = lambda s: html.escape(s, quote=False)
    sense_rows = []
    raw_senses = data.get('senses')
    if isinstance(raw_senses, list):
        for item in raw_senses[:3]:
            if isinstance(item, dict):
                pos, zh = clip(item.get('pos'), 12), clip(item.get('zh'), 45)
                if zh:
                    pos_html = f'<span class="pos">{esc(pos)}</span>' if pos else ''
                    sense_rows.append(f'<div class="gloss-sense">{pos_html}<span class="gloss-zh">{esc(zh)}</span></div>')
    if not any((roots, mnemonic, sense_rows, core_zh, core_en)):
        raise ValueError(f'LLM returned no memory hints: {clip(content, 120)}')
    lemma = str(data.get('lemma') or word).strip().lower()
    if is_phrase(word):
        lemma = word
    else:
        lemma = lemma if WORD.fullmatch(lemma) else word
    result = dict(lemma=lemma, Roots=html.escape(roots), Mnemonic=html.escape(mnemonic))
    if sense_rows or core_zh or core_en:
        parts = list(sense_rows) if sense_rows else ([f'<div class="gloss-zh">{esc(core_zh)}</div>'] if core_zh else [])
        if core_en:
            parts.append(f'<div class="gloss-en">{esc(core_en)}</div>')
        result['CoreGloss'] = ''.join(parts)
    if 'synonyms' in data and isinstance(data['synonyms'], list):
        syns = []
        for item in data['synonyms'][:3]:
            if isinstance(item, dict):
                sw = clip(item.get('word'), 30)
                sz = clip(re.sub(r'^[≈≠~\s]+', '', str(item.get('zh') or '')), 18)
                kind = '≠' if str(item.get('kind') or '').strip() == '≠' else '≈'
                if sw:
                    sz_html = f' <span class="translation">{esc(sz)}</span>' if sz else ''
                    syns.append(f'<div class="syn-item"><span class="syn-mark">{kind}</span><b>{esc(sw)}</b>{sz_html}</div>')
        result['Related'] = ''.join(syns)
    collocs = []
    raw_collocs = data.get('collocations')
    if isinstance(raw_collocs, list):
        for item in raw_collocs[:3]:
            if isinstance(item, dict):
                en, zh = clip(item.get('en'), 50), clip(item.get('zh'), 24)
                if en:
                    zh_html = f'<span class="colloc-zh">{esc(zh)}</span>' if zh else ''
                    collocs.append(f'<span class="colloc"><b>{esc(en)}</b>{zh_html}</span>')
            elif isinstance(item, str) and item.strip():
                collocs.append(f'<span class="colloc"><b>{esc(clip(item, 60))}</b></span>')
    if collocs:
        result['Collocations'] = ''.join(collocs)
    example = clip(data.get('example'), 140)
    translation = clip(data.get('translation'), 80)
    if example:
        sentence = highlight_target(esc(example), lemma)
        trans_html = f'<div class="translation">{esc(translation)}</div>' if translation else ''
        result['BetterExample'] = f'<div class="example"><div>{sentence}</div>{trans_html}</div>'
        result['_example_text'] = example
    return result


def parse_phrase_vet(content, phrase):
    data = parse_json_object(content)
    useful = bool(data.get('useful'))
    canonical = ' '.join(str(data.get('canonical') or phrase).strip().replace('’', "'").lower().split())
    if not (PHRASE.fullmatch(canonical) or WORD.fullmatch(canonical)):
        canonical = phrase
    return useful, canonical


def ask_llm(system, word, gloss, config, hint=''):
    user = f'词条：{word}\n释义参考：{gloss}'
    if hint:
        user += f'\n限定义项：{hint}'
    body = {'model': config['model'], 'temperature': 0.3, 'messages': [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user}]}
    request = urllib.request.Request(config['url'], data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + config['key']})
    data = fetch_json('LLM', request, 60)
    try:
        return data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f'LLM response format unexpected: {clip(json.dumps(data, ensure_ascii=False), 200)}') from exc


def memory_fields(word, gloss, config, hint=''):
    return parse_memory(ask_llm(MEMORY_PROMPT, word, gloss, config, hint=hint), word)


def vet_phrase(phrase, gloss, config):
    return parse_phrase_vet(ask_llm(PHRASE_PROMPT, phrase, gloss, config), phrase)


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
_upgrade_retry = {}
_azure_retry = {}
EX_PLAY_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>'


def extract_example_sentence(example_html):
    """Extract the plain English sentence from BetterExample HTML."""
    if not example_html:
        return ''
    match = (re.search(r'<span class="ex-text">(.*?)</span>', example_html, re.S)
             or re.search(r'<div class="example">\s*<div>(.*?)</div>', example_html, re.S))
    if not match:
        return ''
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', match[1])).split())


def embed_example_audio(example_html, filename):
    """Attach a click-to-play <audio preload="none"> button inside BetterExample (never autoplays)."""
    if not example_html or not filename:
        return example_html
    safe = html.escape(filename, quote=True)
    controls = (f'<span role="button" tabindex="0" class="ex-play" aria-label="朗读例句" title="点击或按 G 朗读例句">'
                f'{EX_PLAY_SVG}</span><audio preload="none" src="{safe}"></audio>')
    if '<span class="ex-text">' in example_html:
        return re.sub(
            r'(<div class="ex-line"><span class="ex-text">.*?</span>).*?(</div>)',
            lambda m: m[1] + controls + m[2], example_html, count=1, flags=re.S)
    return re.sub(
        r'(<div class="example">\s*)<div>(.*?)</div>',
        lambda m: f'{m[1]}<div class="ex-line"><span class="ex-text">{m[2]}</span>{controls}</div>',
        example_html, count=1, flags=re.S)


def attach_example_audio(call, fields, speak_fn=None, tts=None):
    """Synthesize natural Azure Neural audio for BetterExample and embed click-to-play controls.

    ExampleAudio stores [sound:...] only for Anki Check Media & AnkiWeb sync (never rendered in
    the template), so Show Answer never auto-reads the example sentence.
    """
    sentence = fields.pop('_example_text', None)
    if not sentence or not fields.get('BetterExample'):
        return
    if speak_fn is None:
        cfg = tts if tts is not None else tts_config()
        if not cfg:
            return
        speak_fn = lambda text: make_sentence_audio(text, config=cfg)
    try:
        path = speak_fn(sentence)
        if not path:
            return
        filename = call('storeMediaFile', filename=path.name, path=str(path))
        if filename and not any(c in filename for c in '[]\r\n'):
            fields['ExampleAudio'] = f'[sound:{filename}]'
            fields['BetterExample'] = embed_example_audio(fields['BetterExample'], filename)
    except AnkiUnavailable:
        raise
    except Exception as exc:
        logging.warning('Example audio skipped: %s', exc)


def call_memory(generate, word, gloss, config, hint=''):
    if hint:
        try:
            return generate(word, gloss, config, hint=hint)
        except TypeError:
            return generate(word, f'{gloss}（限定：{hint}）', config)
    return generate(word, gloss, config)


def is_reviewing(call):
    """True while the user has a card open in Anki's reviewer; avoid writes that redraw it and interrupt audio."""
    try:
        return bool(call('guiCurrentCard'))
    except AnkiUnavailable:
        raise
    except Exception:
        return False


_held = {}  # note id -> {'fields', 'add', 'remove'}: finished background work waiting for the reviewer to close.


def load_note(call, note_id):
    """Read a note as it will look once its held write lands, so later steps build on that."""
    note = (call('notesInfo', notes=[note_id]) or [None])[0]
    if not note or not note.get('fields'):
        return None
    held = _held.get(note_id)
    if held:
        note['fields'].update({name: {'value': value} for name, value in held['fields'].items()})
        note['tags'] = sorted((set(note.get('tags') or []) | held['add']) - held['remove'])
    return note


def save_note(call, note_id, fields, add, remove=()):
    """Queue a finished note and write it now unless a card is open in the reviewer."""
    held = _held.setdefault(note_id, {'fields': {}, 'add': set(), 'remove': set()})
    held['fields'].update(fields)
    held['add'] |= set(add)
    held['remove'] |= set(remove)
    flush_held(call)


def flush_held(call):
    """Write held notes until the user opens a card; Anki closing keeps the rest for next time."""
    for note_id, held in list(_held.items()):
        if is_reviewing(call):
            return
        try:
            if held['fields']:
                call('updateNoteFields', note={'id': note_id, 'fields': held['fields']})
            if held['add']:
                call('addTags', notes=[note_id], tags=' '.join(sorted(held['add'])))
            if held['remove']:
                call('removeTags', notes=[note_id], tags=' '.join(sorted(held['remove'])))
        except AnkiUnavailable:
            raise
        except Exception as exc:  # e.g. the note was deleted; do not pay to regenerate it on every scan.
            _wordlist_retry[note_id] = _azure_retry[note_id] = time.time() + 3600
            logging.warning('Update dropped for note %s: %s', note_id, exc)
        del _held[note_id]


def add_missing_example_buttons(call):
    """Older cards have example audio but no play button in BetterExample; add it without any network work."""
    scope = f'note:"{MODEL}"' + (f' OR deck:"{WORDLIST_DECK}"' if WORDLIST_DECK else '')
    ids = call('findNotes', query=f'({scope}) ExampleAudio:_* BetterExample:_* -BetterExample:*ex-play*') or []
    for start in range(0, len(ids), 100):
        for note in call('notesInfo', notes=ids[start:start + 100]) or []:
            if not note or not note.get('fields') or note['noteId'] in _held:
                continue
            value = lambda name: note['fields'].get(name, {}).get('value', '')
            sound = re.fullmatch(r'\[sound:([^\[\]]+)\]', value('ExampleAudio').strip())
            better = embed_example_audio(value('BetterExample'), html.unescape(sound[1])) if sound else ''
            if 'ex-play' not in better:
                continue
            if is_reviewing(call):
                return
            call('updateNoteFields', note={'id': note['noteId'], 'fields': {'BetterExample': better}})


def wordlist_new_batch(call, tag, lookahead):
    """Return upcoming un-suspended new word-list notes needed to keep `lookahead` cards pre-warmed."""
    base = f'deck:"{WORDLIST_DECK}" is:new -is:suspended -tag:in-easydict'
    if lookahead is not None:
        ready = len(call('findNotes', query=f'{base} tag:{tag}') or [])
        need = max(0, lookahead - ready)
        if not need:
            return []
        return (call('findNotes', query=f'{base} -tag:{tag}') or [])[:need]
    return call('findNotes', query=f'{base} -tag:{tag}') or []


def enrich_wordlist(call, config, now, fetch=dictionary_fields, generate=memory_fields,
                    budget=WORDLIST_SECONDS, speak_sentence=None, lookahead=WORDLIST_LOOKAHEAD):
    """Give active and up to `lookahead` upcoming word-list notes the v8 dictionary entry and hints.

    Cards already in study go first, then up to `lookahead` upcoming new cards so unscreened words
    far in the future do not burn LLM/TTS quota. Suspended cards (`known`) are skipped until active.
    Runs during reviews too: results are held and written once the reviewer closes.
    Returns True when the budget ran out with notes left.
    """
    started = time.monotonic()
    study_query = f'deck:"{WORDLIST_DECK}" -tag:{V7_TAG} -tag:in-easydict -is:new -is:suspended'
    batches = (call('findNotes', query=study_query) or [],
               wordlist_new_batch(call, V7_TAG, lookahead))
    for note_ids in batches:
        for note_id in note_ids:
            if _wordlist_retry.get(note_id, 0) > now or V7_TAG in _held.get(note_id, {}).get('add', ()):
                continue
            if time.monotonic() - started > budget:
                return True
            note = load_note(call, note_id)
            if not note:
                continue
            value = lambda name: note['fields'].get(name, {}).get('value', '')
            tags = set(note.get('tags') or [])
            word = list_word(value('Word'))
            hint = html.unescape(re.sub(r'<[^>]+>', ' ', value('Hint'))).strip()
            try:
                fields = {}
                if RICH_TAG not in tags:
                    try:
                        fields = fetch(word)
                    except ValueError as exc:
                        fields = {}  # Youdao has no entry; the list's own Meaning stays on the card.
                        logging.info('No dictionary entry for word-list note %s: %s', note_id, exc)
                    if hint:
                        fields.pop('Definition', None)  # The card asks for one sense; keep the list's meaning.
                gloss = html.unescape(re.sub(r'<[^>]+>', ' ', value('Meaning')))
                memory = call_memory(generate, word, clip(gloss, 200), config, hint=hint)
                memory.pop('lemma', None)
                merged = {**fields, **memory}
                if value('BetterExample') and 'easydict_azex2_' in value('BetterExample'):
                    merged.pop('BetterExample', None)
                    merged.pop('_example_text', None)
                else:
                    attach_example_audio(call, merged, speak_sentence)
            except AnkiUnavailable:
                raise
            except Exception as exc:
                _wordlist_retry[note_id] = now + 3600
                logging.warning('Word-list enrichment deferred for note %s: %s', note_id, exc)
                continue
            save_note(call, note_id, merged, {RICH_TAG, V7_TAG}, {LEGACY_V7_TAG} & tags)
            logging.info('Enriched word-list note %s', note_id)
    return False


def upgrade_lookup_notes(call, config, now, generate=memory_fields, budget=60, speak_sentence=None):
    """Backfill active lookup notes with v8 fields (POS CoreGloss, clean Related, Collocations, BetterExample)."""
    started = time.monotonic()
    query = f'note:"{MODEL}" -is:suspended -tag:{V7_TAG}'
    for note_id in call('findNotes', query=query) or []:
        if time.monotonic() - started > budget:
            return
        if _upgrade_retry.get(note_id, 0) > now:
            continue
        if is_reviewing(call):
            return
        note = (call('notesInfo', notes=[note_id]) or [None])[0]
        if not note or not note.get('fields'):
            continue
        value = lambda name: html.unescape(re.sub(r'<[^>]+>', ' ', note['fields'].get(name, {}).get('value', ''))).strip()
        word = list_word(note['fields'].get('Word', {}).get('value', ''))
        if not word:
            continue
        gloss = clip(value('Definition') or value('Meaning'), 200)
        try:
            fields = generate(word, gloss, config)
            fields.pop('lemma', None)
            existing_ex = note['fields'].get('BetterExample', {}).get('value', '')
            if existing_ex and 'easydict_azex2_' in existing_ex:
                fields.pop('BetterExample', None)
                fields.pop('_example_text', None)
            else:
                attach_example_audio(call, fields, speak_sentence)
        except AnkiUnavailable:
            raise
        except Exception as exc:
            _upgrade_retry[note_id] = now + 3600
            logging.warning('v8 upgrade deferred for note %s: %s', note_id, exc)
            continue
        call('updateNoteFields', note={'id': note_id, 'fields': fields})
        call('addTags', notes=[note_id], tags=V7_TAG)
        if LEGACY_V7_TAG in set(note.get('tags') or []):
            call('removeTags', notes=[note_id], tags=LEGACY_V7_TAG)
        logging.info('Upgraded lookup note %s to %s', note_id, V7_TAG)


def vet_phrases(db, now, config, vet=vet_phrase):
    """Filter 2-3 word English lookups via LLM; promote genuine phrasal verbs/idioms into words."""
    rows = db.execute("SELECT phrase, meaning, seen, looked FROM phrase_candidates "
                      "WHERE status='pending' AND retry_at<=? LIMIT 3", (now,)).fetchall()
    for phrase, meaning, seen, looked in rows:
        try:
            useful, canonical = vet(phrase, clip(meaning, 200), config)
        except Exception as exc:
            db.execute('UPDATE phrase_candidates SET retry_at=? WHERE phrase=?', (now + 3600, phrase))
            db.commit()
            logging.warning('Phrase vetting deferred for %r: %s', phrase, exc)
            continue
        if useful:
            db.execute("UPDATE phrase_candidates SET status='accepted' WHERE phrase=?", (phrase,))
            old = db.execute('SELECT 1 FROM words WHERE word=?', (canonical,)).fetchone()
            if not old:
                db.execute('INSERT INTO words (word,meaning,seen,note_id,looked) VALUES (?, ?, ?, NULL, ?)',
                           (canonical, meaning, seen, looked))
            logging.info('Accepted phrase %r as %r', phrase, canonical)
        else:
            db.execute("UPDATE phrase_candidates SET status='rejected' WHERE phrase=?", (phrase,))
            logging.info('Rejected non-idiomatic phrase %r', phrase)
        db.commit()


def find_note(call, word):
    ids = call('findNotes', query=f'note:"{MODEL}" "Word:{word}"')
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
        call('updateNoteFields', note={'id': note_id, 'fields': {
            'Word': lemma, 'Audio': '', 'Listen': '', 'CoreGloss': '', 'Collocations': '',
            'BetterExample': '', 'ExampleAudio': '', 'Related': '', 'Roots': '', 'Mnemonic': '',
        }})
        call('removeTags', notes=[note_id], tags=f'{V7_TAG} {LEGACY_V7_TAG} {AZURE_TAG} {LEGACY_AZURE_TAG}')
        target = note_id
    if known:
        db.execute('DELETE FROM words WHERE word=?', (word,))
        db.execute('UPDATE words SET note_id=? WHERE word=?', (target, lemma))
    else:
        db.execute('UPDATE words SET word=?, note_id=?, rich_json=NULL, enriched=0, retry_at=0, '
                   'audio_done=0, audio_retry_at=0, llm_done=0, llm_retry_at=0, tiered=0, tier_retry_at=0 WHERE word=?',
                   (lemma, target, word))
    logging.info('Merged %s into %s', word, lemma)


def memorize(db, now, config, call=None, generate=memory_fields, speak_sentence=None):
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
                attach_example_audio(call, fields, speak_sentence)
                call('updateNoteFields', note={'id': note_id, 'fields': fields})
                if 'CoreGloss' in fields:
                    call('addTags', notes=[note_id], tags=V7_TAG)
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
# Files this script synthesized with `say`; they are replaced once dictionary/neural audio exists.
SPOKEN_AUDIO = re.compile(r'\[sound:easydict_[0-9a-f]{24}\.mp3\]')
AZURE_AUDIO = re.compile(r'\[sound:easydict_az2_[0-9a-f]{24}\.mp3\]')


def tts_config():
    """Read optional Microsoft Azure Speech credentials from env vars or private ROOT/tts.json."""
    key = os.environ.get('EASYDICT_ANKI_AZURE_KEY') or os.environ.get('AZURE_SPEECH_KEY') or ''
    region = os.environ.get('EASYDICT_ANKI_AZURE_REGION') or os.environ.get('AZURE_SPEECH_REGION') or ''
    voices_env = os.environ.get('EASYDICT_ANKI_AZURE_VOICES', '').strip()
    voices = [v.strip() for v in voices_env.split(',') if v.strip()] if voices_env else []
    path = ROOT / 'tts.json'
    if (not key or not region or not voices) and path.exists():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            key = key or str(data.get('key') or '').strip()
            region = region or str(data.get('region') or '').strip()
            if not voices and isinstance(data.get('voices'), list):
                voices = [str(v).strip() for v in data['voices'] if str(v).strip()]
        except (OSError, ValueError) as exc:
            logging.warning('Failed to read %s: %s', path, exc)
    if not key or not region:
        return None
    return {'key': key, 'region': region, 'voices': voices or list(DEFAULT_AZURE_VOICES)}


def pick_azure_voice(text, voices):
    """Deterministically rotate across voices per word/sentence for high-variability listening."""
    pool = voices or DEFAULT_AZURE_VOICES
    idx = int(hashlib.sha256(text.encode('utf-8')).hexdigest()[:8], 16) % len(pool)
    return pool[idx]


def azure_audio(text, directory, config, prefix='easydict_az2_', is_sentence=False):
    """Synthesize natural neural speech via Azure Speech REST API (stdlib only, 24kHz mono MP3).

    Isolated words use MultilingualNeural + 220ms Leading-exact silence (DragonHD clips isolated
    word onsets and ignores mstts:silence); full sentences use DragonHD + 200ms SSML break.
    """
    voice = pick_azure_voice(text, config.get('voices'))
    if not is_sentence and ':DragonHDLatestNeural' in voice:
        voice = voice.replace(':DragonHDLatestNeural', 'MultilingualNeural')
    mode = 'sent-v2' if is_sentence else 'word-v2'
    digest = hashlib.sha256(f'azure-{mode}:{voice}:{text}'.encode('utf-8')).hexdigest()[:24]
    target = directory / f'{prefix}{digest}.mp3'
    if target.exists() and target.stat().st_size > 1000:
        return target
    url = f'https://{config["region"]}.tts.speech.microsoft.com/cognitiveservices/v1'
    escaped = html.escape(text, quote=False)
    candidates = [voice]
    if ':DragonHDLatestNeural' in voice:
        candidates.append(voice.replace(':DragonHDLatestNeural', 'MultilingualNeural'))
    last_error = None
    for candidate in candidates:
        if is_sentence:
            inner = f'<break time="200ms"/>{escaped}'
        else:
            inner = f'<mstts:silence type="Leading-exact" value="220ms"/><mstts:silence type="Tailing-exact" value="150ms"/>{escaped}'
        ssml = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
                f'xmlns:mstts="https://www.w3.org/2001/mstts" xml:lang="en-US">'
                f'<voice name="{candidate}">{inner}</voice></speak>').encode('utf-8')
        request = urllib.request.Request(url, data=ssml, headers={
            'Ocp-Apim-Subscription-Key': config['key'],
            'Content-Type': 'application/ssml+xml',
            'X-Microsoft-OutputFormat': 'audio-24khz-48kbitrate-mono-mp3',
            'User-Agent': 'EasydictAnkiSync',
        })
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                data = response.read()
        except urllib.error.HTTPError as exc:
            last_error = RuntimeError(f'Azure TTS HTTP {exc.code} ({candidate})')
            if exc.code in (400, 404) and candidate != candidates[-1]:
                continue
            raise last_error from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f'Azure TTS unreachable: {exc.reason}') from exc
        if len(data) < 500:
            raise RuntimeError(f'Azure TTS returned empty audio ({len(data)} bytes)')
        partial = target.with_suffix('.part')
        partial.write_bytes(data)
        partial.replace(target)
        return target
    raise last_error or RuntimeError('Azure TTS failed')


def make_audio(word, config=None):
    """Prefer Azure Neural TTS when configured, then Youdao dictionary audio, then macOS say."""
    if not (WORD.fullmatch(word) or PHRASE.fullmatch(word)):
        raise ValueError('Invalid audio word')
    directory = ROOT / 'audio'
    directory.mkdir(parents=True, exist_ok=True)
    cfg = config if config is not None else tts_config()
    if cfg:
        try:
            return azure_audio(word, directory, cfg, prefix='easydict_az2_', is_sentence=False)
        except Exception as exc:
            logging.warning('Azure word audio fallback for %r: %s', word, exc)
    return youdao_audio(word, directory) or speak(word, directory)


def make_sentence_audio(sentence, config=None):
    """Synthesize a natural portable MP3 for an English example sentence (Azure DragonHD TTS)."""
    clean = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', str(sentence or ''))).split())
    if not clean or len(clean) > 200 or not re.search(r'[A-Za-z]', clean):
        raise ValueError('Invalid example sentence')
    directory = ROOT / 'audio'
    directory.mkdir(parents=True, exist_ok=True)
    cfg = config if config is not None else tts_config()
    if cfg:
        return azure_audio(clean, directory, cfg, prefix='easydict_azex2_', is_sentence=True)
    return speak(clean, directory, prefix='easydict_ex_')


def upgrade_azure_audio(call, tts, now, budget=45, synth_word=None, synth_sentence=None,
                        lookahead=WORDLIST_LOOKAHEAD):
    """Gradually upgrade active lookup & up to `lookahead` upcoming word-list cards to padded Azure Neural TTS.

    Like enrich_wordlist, holds writes during reviews and returns True when the budget ran out with notes left.
    """
    started = time.monotonic()
    directory = ROOT / 'audio'
    directory.mkdir(parents=True, exist_ok=True)
    synth_word = synth_word or (lambda text: azure_audio(text, directory, tts, prefix='easydict_az2_', is_sentence=False))
    synth_sentence = synth_sentence or (lambda text: azure_audio(text, directory, tts, prefix='easydict_azex2_', is_sentence=True))
    batches = []
    if WORDLIST_DECK:
        batches.append(call('findNotes', query=f'deck:"{WORDLIST_DECK}" -is:new -is:suspended -tag:in-easydict -tag:{AZURE_TAG}') or [])
    batches.append(call('findNotes', query=f'note:"{MODEL}" -is:suspended -tag:{AZURE_TAG}') or [])
    if WORDLIST_DECK:
        batches.append(wordlist_new_batch(call, AZURE_TAG, lookahead))
    for note_ids in batches:
        for note_id in note_ids:
            if _azure_retry.get(note_id, 0) > now or AZURE_TAG in _held.get(note_id, {}).get('add', ()):
                continue
            if time.monotonic() - started > budget:
                return True
            note = load_note(call, note_id)
            if not note:
                continue
            value = lambda name: note['fields'].get(name, {}).get('value', '')
            word = list_word(value('Word'))
            if not word:
                continue
            try:
                updates = {}
                if not AZURE_AUDIO.fullmatch(value('Audio')):
                    path = synth_word(word)
                    filename = call('storeMediaFile', filename=path.name, path=str(path))
                    if filename and not any(c in filename for c in '[]\r\n'):
                        sound = f'[sound:{filename}]'
                        updates['Audio'] = sound
                        if 'Listen' in note['fields'] and value('Listen'):
                            updates['Listen'] = sound
                better = value('BetterExample')
                if better and 'easydict_azex2_' not in better:
                    sentence = extract_example_sentence(better)
                    if sentence:
                        ex_path = synth_sentence(sentence)
                        ex_name = call('storeMediaFile', filename=ex_path.name, path=str(ex_path))
                        if ex_name and not any(c in ex_name for c in '[]\r\n'):
                            updates['ExampleAudio'] = f'[sound:{ex_name}]'
                            updates['BetterExample'] = embed_example_audio(better, ex_name)
                save_note(call, note_id, updates, {AZURE_TAG}, {LEGACY_AZURE_TAG} & set(note.get('tags') or []))
                logging.info('Upgraded audio to Azure Neural v2 for note %s', note_id)
            except AnkiUnavailable:
                raise
            except Exception as exc:
                _azure_retry[note_id] = now + 3600
                logging.warning('Azure audio upgrade deferred for note %s: %s', note_id, exc)
    return False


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


def speak(word, directory, prefix='easydict_'):
    """Synthesize once locally; cache a small, portable MP3 for AnkiWeb."""
    digest = hashlib.sha256((VOICE + '-mp3-v1:' + word).encode()).hexdigest()[:24]
    target = directory / f'{prefix}{digest}.mp3'
    if target.exists() and target.stat().st_size > 100:
        return target
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        aiff = pathlib.Path(tmp) / 'speech.aiff'
        mp3 = pathlib.Path(tmp) / 'speech.mp3'
        if not FFMPEG:
            raise RuntimeError('ffmpeg is required to create MP3 audio')
        subprocess.run(['/usr/bin/say', '-v', VOICE, '-r', '165', '-o', str(aiff), '--', word],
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
                info, relooked = notes[0], lookups >= 2
                phrase = is_phrase(word)
                level = 'common' if phrase else tier(word)
                listed = [] if phrase else wordlist_notes(call, word)
                if listed and level == 'rare':
                    level = 'common'  # The curated list vouches for it.
                call('removeTags', notes=[note_id], tags=TIER_TAGS)
                call('addTags', notes=[note_id], tags='freq-' + level + (' phrase' if phrase else '')
                     + (' relookup' if relooked else '') + (' wordlist' if listed else ''))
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
    db.execute("""CREATE TABLE IF NOT EXISTS phrase_candidates (
        phrase TEXT PRIMARY KEY, meaning TEXT NOT NULL, seen REAL NOT NULL,
        looked REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        retry_at REAL NOT NULL DEFAULT 0)""")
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
        if record.get('queryFromLanguage') != 'English':
            continue
        raw = record.get('queryText', '').strip().replace('’', "'")
        if '\n' in raw or '\r' in raw:
            continue
        word = ' '.join(raw.lower().split())
        single = bool(WORD.fullmatch(word))
        phrase = (not single) and bool(PHRASE.fullmatch(word))
        if not single and not phrase:
            continue
        at = lookup_time(record)
        meaning = (record.get('translatedResult') or '').strip()
        if not re.search(r'[\u3400-\u9fff]', meaning):
            meaning = ''
        if phrase:
            old_word = db.execute('SELECT meaning, looked FROM words WHERE word=?', (word,)).fetchone()
            if old_word is not None:
                if at and at > (old_word[1] or 0) + RELOOKUP_SECONDS:
                    db.execute('UPDATE words SET looked=?, lookups=lookups+1, tiered=0, tier_retry_at=0 WHERE word=?', (at, word))
                continue
            if meaning and not db.execute('SELECT 1 FROM phrase_candidates WHERE phrase=?', (word,)).fetchone():
                db.execute('INSERT INTO phrase_candidates (phrase,meaning,seen,looked) VALUES (?, ?, ?, ?)',
                           (word, meaning, now, at or now))
            continue
        alias = db.execute('SELECT lemma FROM aliases WHERE word=?', (word,)).fetchone()
        word = alias[0] if alias else word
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
    if config:
        vet_phrases(db, now, config)
    pending = db.execute('SELECT word, meaning FROM words WHERE note_id IS NULL AND meaning != ? AND seen <= ?', ('', now - 15)).fetchall()
    needs_enrichment = db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND enriched=0 AND retry_at<=? LIMIT 1', (now,)).fetchone()
    needs_audio = db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND audio_done=0 AND audio_retry_at<=? LIMIT 1', (now,)).fetchone()
    needs_memory = config and db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND llm_done=0 AND llm_retry_at<=? LIMIT 1', (now,)).fetchone()
    needs_tier = RANKS and db.execute('SELECT 1 FROM words WHERE note_id IS NOT NULL AND tiered=0 AND tier_retry_at<=? LIMIT 1', (now,)).fetchone()
    if not pending and not needs_enrichment and not needs_audio and not needs_memory and not needs_tier:
        return 0
    if call('getActiveProfile') != PROFILE:
        raise RuntimeError(f'Waiting for Anki profile {PROFILE}')
    if is_reviewing(call):
        return 0
    flush_held(call)  # Before a lookup note can be renamed to its lemma.
    call('createDeck', deck=DECK)
    if MODEL not in call('modelNames'):
        call('createModel', modelName=MODEL, inOrderFields=['Word', 'Meaning'],
             css='.card { font-family: -apple-system, Arial; font-size: 28px; text-align: center; } .meaning { font-size: 23px; line-height: 1.6; }',
             cardTemplates=[{'Name': '英文 → 中文', 'Front': '{{Word}}',
                             'Back': '{{FrontSide}}<hr id="answer"><div class="meaning">{{Meaning}}</div>'}])
        setup_model(call)
    else:
        ensure_model_style(call)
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


def tend(db, now, call=api, config=llm_config, tts=tts_config):
    """Work that does not wait for new lookups: reminder, model updates, v7/Azure backfill, leech hints.

    Returns True while upcoming cards still need work, so the next scan starts sooner.
    """
    remind(db, now, call)
    settings = config()
    azure = tts()
    try:
        if call('getActiveProfile') != PROFILE:
            return
        more = False
        if not is_reviewing(call):
            flush_held(call)
            ensure_model_style(call)
            if WORDLIST_DECK:
                style_wordlist(call)
                sync_wordlist_aural(call)
            add_missing_example_buttons(call)
            if settings:
                coach_leeches(call, settings, now)
                upgrade_lookup_notes(call, settings, now, budget=WORDLIST_SECONDS // 3)
        # A review session can fill all the time Anki is open, so the slow network work must not wait for it.
        if settings and WORDLIST_DECK:
            more = bool(enrich_wordlist(call, settings, now, budget=WORDLIST_SECONDS // 3))
        if azure:
            more = bool(upgrade_azure_audio(call, azure, now, budget=WORDLIST_SECONDS // 3)) or more
        return more
    except AnkiUnavailable:
        pass  # Anki is closed; try again on the next scan.


def wait(seconds, call=api):
    """Sleep until the next scan, writing held notes as soon as the reviewer closes."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(left, HELD_CHECK_SECONDS) if _held else left)
        if _held:
            try:
                flush_held(call)
            except AnkiUnavailable:
                pass  # Anki is closed; keep the notes for its next start.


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
        more = False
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
            more = tend(db, time.time())
            report('Background card work', None)
        except Exception as exc:
            report('Background card work', f'Reminder, word-list or leech work failed: {exc}')
        if args.once:
            break
        wait(HELD_CHECK_SECONDS if more else POLL_SECONDS)


if __name__ == '__main__':
    main()
