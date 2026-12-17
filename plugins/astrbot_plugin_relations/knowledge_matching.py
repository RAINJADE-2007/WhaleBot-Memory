"""Small lexical helpers for selecting source-backed reading notes."""
import re


def search_terms(query, omit=()):
    text = str(query or "").casefold()[:500]
    for word in sorted(omit, key=len, reverse=True):
        text = text.replace(word.casefold(), " ")
    parts = re.split(
        r"[^a-z0-9\u4e00-\u9fff]+|为什么|怎么样|怎么想|怎么看|讲了什么|说了什么|"
        r"可以剧透|允许剧透|不要剧透|不剧透|剧透|聊一聊|说一说|你觉得|说说|聊聊|"
        r"关于|最后|是否|能否|到底|为何|可以|不能|是谁|去了哪|去哪|是什么|"
        r"被(?:运|带|送|搬|放|移)到|运往|哪里|在哪|怎么|多少|哪些|怎样|主线|结局|剧情|看法|观点|你对|对她|对他|[的了吗呢里]", text)
    return tuple(dict.fromkeys(part for part in parts if len(part) >= 2))[:16]


def bigrams(terms):
    return tuple(dict.fromkeys(term[i:i+2] for term in terms
                               if not term.isascii() for i in range(len(term)-1)))[:64]


def match_score(text, terms, grams):
    text = str(text or "").casefold()
    exact = sum(term in text for term in terms)
    partial = sum(gram in text for gram in grams)
    return 100 * exact + 5 * partial if exact or partial >= 2 else 0


def rank_note(note, terms, grams):
    """Prefer a relevant claim and retain the interpretations supported alongside it."""
    highest = 0
    def score(item):
        return match_score(item["text"] + " " + item["evidence"], terms, grams)
    for field in ("facts", "interpretations", "opinions"):
        items = note.get(field) or []
        items.sort(key=score, reverse=True)
        if items:
            highest = max(highest, score(items[0]))
    if highest:
        matching_quotes = {item["evidence"] for field in ("facts", "interpretations", "opinions")
                           for item in note.get(field, []) if score(item)}
        for field in ("facts", "interpretations", "opinions"):
            note[field] = [item for item in note.get(field, []) if item["evidence"] in matching_quotes]
        if not note["facts"]:
            item = (note["interpretations"] or note["opinions"])[0]
            note["facts"] = [{"text": item["evidence"], "evidence": item["evidence"]}]
        note["questions"] = [q for q in note.get("questions", []) if match_score(q, terms, grams)]
    return highest
