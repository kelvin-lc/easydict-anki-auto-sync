#!/usr/bin/env python3
"""Local pages for screening a premade Anki deck.

`/` crosses out words you know by sight: those notes are tagged `known` and suspended.
`/listen` replays the known words by sound only: words you cannot place go back into
study (tag `aural`), words you can are tagged `heard` and not asked again.
Needs Anki open with AnkiConnect. Only listens on 127.0.0.1.
"""
import argparse
import base64
import html
import json
import pathlib
import re
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sync import AnkiUnavailable, RANKS, api, list_word, stems

KNOWN_TAG = 'known'
HEARD_TAG = 'heard'
AURAL_TAG = 'aural'
LEVELS = ['A1', 'A2', 'B1', 'B2', 'C1', 'C2']
PAGE = pathlib.Path(__file__).with_name('screen_known.html')
LISTEN_PAGE = pathlib.Path(__file__).with_name('screen_listen.html')


def text(value):
    value = html.unescape(re.sub(r'<[^>]+>', ' ', value or '')).replace('\xa0', ' ')
    return ' '.join(value.split())


def word_rank(word):
    head = list_word(word)
    return min((RANKS[s] for s in stems(head) if s in RANKS), default=99999)


def build_items(notes, suspended):
    """Words to screen, plus how many were hidden because they are suspended for other reasons."""
    items, hidden = [], 0
    for item in notes:
        fields = item['fields']
        value = lambda name: fields.get(name, {}).get('value', '')
        tags = {tag.lower() for tag in item.get('tags', [])}
        known = KNOWN_TAG in tags
        if not known and any(card in suspended for card in item.get('cards', [])):
            hidden += 1  # e.g. tagged in-easydict: the lookup deck already teaches it.
            continue
        sound = re.search(r'\[sound:([^\]]+)\]', value('Audio'))
        word = text(value('Word'))
        items.append({'id': item['noteId'], 'word': word, 'meaning': text(value('Meaning')),
                      'usage': text(value('Usage')), 'level': text(value('Level')) or '其他',
                      'audio': sound[1] if sound else '', 'known': known,
                      'heard': HEARD_TAG in tags, 'rank': word_rank(word)})
    rank = lambda level: LEVELS.index(level) if level in LEVELS else len(LEVELS)
    items.sort(key=lambda i: (rank(i['level']), i['word'].lower()))
    return items, hidden


def apply_changes(call, known, unknown, allowed):
    known = [i for i in known if isinstance(i, int) and i in allowed]
    unknown = [i for i in unknown if isinstance(i, int) and i in allowed]
    cards = lambda notes: call('findCards', query='nid:' + ','.join(map(str, notes)))
    if known:
        call('addTags', notes=known, tags=KNOWN_TAG)
        call('suspend', cards=cards(known))
    if unknown:
        call('removeTags', notes=unknown, tags=f'{KNOWN_TAG} {AURAL_TAG}')
        for note_id in unknown:
            call('updateNoteFields', note={'id': note_id, 'fields': {'AudioOnly': ''}})
        call('unsuspend', cards=cards(unknown))
    return len(known), len(unknown)


def mark_heard(call, note_id, heard, undo=False):
    """Record one listening check of a known word; undo reverses the previous call.

    Missed words get AudioOnly=1 so they return to Anki as pure listening cards,
    whereas sight-unknown words remain bimodal (word + audio).
    """
    cards = lambda: call('findCards', query=f'nid:{note_id}')
    if heard:
        call('removeTags' if undo else 'addTags', notes=[note_id], tags=HEARD_TAG)
    elif undo:
        call('removeTags', notes=[note_id], tags=AURAL_TAG)
        call('addTags', notes=[note_id], tags=KNOWN_TAG)
        call('updateNoteFields', note={'id': note_id, 'fields': {'AudioOnly': ''}})
        call('suspend', cards=cards())
    else:
        call('removeTags', notes=[note_id], tags=KNOWN_TAG)
        call('addTags', notes=[note_id], tags=AURAL_TAG)
        call('updateNoteFields', note={'id': note_id, 'fields': {'AudioOnly': '1'}})
        call('unsuspend', cards=cards())


class Handler(BaseHTTPRequestHandler):
    deck = token = ''
    allowed, sounds = set(), set()

    def log_message(self, *args):
        pass

    def reply(self, status, body, kind='application/json; charset=utf-8'):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def trusted_host(self):
        port = self.server.server_address[1]
        if self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}'):
            return True
        self.reply(403, {'error': 'Open this page through 127.0.0.1.'})
        return False

    def guarded(self, work):
        try:
            work()
        except AnkiUnavailable:
            self.reply(503, {'error': '连不上 Anki。打开 Anki（需要 AnkiConnect）后再试。'})
        except Exception as exc:
            self.reply(500, {'error': f'Anki 返回错误：{exc}'})

    def do_GET(self):
        if not self.trusted_host():
            return
        if self.path in ('/', '/listen'):
            page = (PAGE if self.path == '/' else LISTEN_PAGE).read_text(encoding='utf-8')
            config = json.dumps({'deck': self.deck, 'token': self.token}, ensure_ascii=False).replace('<', '\\u003c')
            page = page.replace('__CONFIG__', config)
            self.reply(200, page.encode(), 'text/html; charset=utf-8')
        elif self.path == '/api/words':
            self.guarded(self.words)
        elif self.path.startswith('/media/'):
            self.guarded(self.media)
        else:
            self.reply(404, {'error': 'Not found'})

    def words(self):
        notes = api('notesInfo', query=f'deck:"{self.deck}"')
        suspended = set(api('findCards', query=f'deck:"{self.deck}" is:suspended'))
        items, hidden = build_items(notes, suspended)
        Handler.allowed = {i['id'] for i in items}
        Handler.sounds = {i['audio'] for i in items if i['audio']}
        self.reply(200, {'deck': self.deck, 'items': items, 'hidden': hidden})

    def media(self):
        name = self.path[len('/media/'):]
        if name not in self.sounds:
            return self.reply(404, {'error': 'Unknown audio file'})
        data = api('retrieveMediaFile', filename=name)
        if not data:
            return self.reply(404, {'error': 'Audio missing from Anki media'})
        self.reply(200, base64.b64decode(data), 'audio/mpeg')

    def do_POST(self):
        if not self.trusted_host():
            return
        if (self.path not in ('/api/apply', '/api/listen')
                or not secrets.compare_digest(self.headers.get('X-Token', ''), self.token)):
            return self.reply(403, {'error': 'Reload the page and try again.'})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
        except ValueError:
            return self.reply(400, {'error': 'Invalid JSON'})
        def apply():
            known, unknown = apply_changes(api, body.get('known', []), body.get('unknown', []), self.allowed)
            self.reply(200, {'known': known, 'unknown': unknown})
        def listen():
            note_id = body.get('id')
            if not isinstance(note_id, int) or note_id not in self.allowed:
                return self.reply(400, {'error': 'Unknown word; reload the page.'})
            mark_heard(api, note_id, bool(body.get('heard')), bool(body.get('undo')))
            self.reply(200, {'ok': True})
        self.guarded(apply if self.path == '/api/apply' else listen)


def main():
    parser = argparse.ArgumentParser(description='Cross out words you already know in an Anki deck')
    parser.add_argument('--deck', default='英语::Oxford 3000', help='deck whose notes have Word / Meaning / Level fields')
    parser.add_argument('--port', type=int, default=8767)
    parser.add_argument('--no-open', action='store_true', help='do not open a browser')
    parser.add_argument('--listen', action='store_true', help='open the listening check of known words')
    args = parser.parse_args()
    Handler.deck, Handler.token = args.deck, secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    url = f'http://127.0.0.1:{args.port}/' + ('listen' if args.listen else '')
    print(f'Screening {args.deck!r} at {url}  (Ctrl+C to stop)')
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
