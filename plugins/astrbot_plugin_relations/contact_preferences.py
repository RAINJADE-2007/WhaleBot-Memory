"""Explicit contact requests, stored per verified person without message text."""
import re
import sqlite3
from contextlib import closing
from pathlib import Path


_QUOTES = re.compile(r'“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|"[^"]*(?:"|$)|‘[^’]*(?:’|$)')
_REPORTED = re.compile(r'(?:别人|同事|朋友|队友|老师|他|她)(?:刚才)?(?:说|骂|夸|问)[：:,，]?[^，。！？；,!?;]*')
_PAUSE = re.compile(r'(?:我|咱们|我们)?(?:今天|现在|这会儿|暂时|先)?(?:不想(?:聊(?:天)?|说话)|不聊(?:天)?|聊到这(?:里|儿)?|静一静|安静一会儿?)'
                    r'|(?:请|你|麻烦你)?(?:先|暂时|现在)?(?:别|不要)(?:再)?(?:发(?:消息)?|说(?:话)?|找我|问(?:我)?|打扰我)'
                    r'|(?:请)?让我(?:静一静|安静一会儿?|自己待一会儿?)')
_STOP = re.compile(r'(?:请|你)?(?:以后|今后)?(?:不要|别)(?:再)?(?:联系我|给我发消息|来找我|来烦我)'
                   r'|(?:不要|别)再(?:给我发|发消息)'
                    r'|(?:以后|今后)(?:都)?(?:不要|别)(?:再)?(?:发(?:消息)?|主动找我)')
_RESUME = re.compile(r'(?:咱们|我们|可以)?(?:继续|接着)聊(?:天)?|现在可以聊(?:天)?')
_OPT_IN = re.compile(r'(?:现在)?(?:可以|允许)(?:再|主动)?(?:联系我|找我|给我发消息)|恢复联系|解除拒收|解除屏蔽')


def own_words(text):
    return _REPORTED.sub(' ', _QUOTES.sub(' ', str(text or ''))).strip()


def _clauses(text):
    words = own_words(text)
    if re.search(r'假如|如果|翻译|举例|什么意思|怎么回|引用', words):
        return []
    return [part.strip().rstrip('啊呀哦哈啦吧了') for part in re.split(r'[，。！？；、,!?;]+', words)]


def contact_action(text):
    for part in _clauses(text):
        if _STOP.fullmatch(part):
            return 'stop'
        if _PAUSE.fullmatch(part):
            return 'pause'
        if _RESUME.fullmatch(part) or _OPT_IN.fullmatch(part):
            return 'resume'
    return ''


def next_preference(previous, action, text):
    if action == 'resume':
        if previous == 'stop' and not any(_OPT_IN.fullmatch(p) for p in _clauses(text)):
            return previous
        return ''
    if action in ('pause','stop'):
        return 'stop' if previous == 'stop' else action
    return previous


class ContactPreferences:
    action = staticmethod(contact_action)

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS contact_preferences(person TEXT PRIMARY KEY, setting TEXT NOT NULL)')

    def paused(self, person):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT 1 FROM contact_preferences WHERE person=?', (str(person),)).fetchone() is not None

    def observe(self, person, text):
        action = contact_action(text)
        if not person or not action:
            return ''
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT setting FROM contact_preferences WHERE person=?', (str(person),)).fetchone()
            setting = next_preference(row[0] if row else '', action, text)
            if setting:
                db.execute('INSERT OR REPLACE INTO contact_preferences VALUES(?,?)', (str(person), setting))
            else:
                db.execute('DELETE FROM contact_preferences WHERE person=?', (str(person),))
        return action
