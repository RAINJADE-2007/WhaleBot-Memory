"""Private, reversible observations about how two people converse.

The caller supplies a verified viewer, source ID and any verified sibling scopes.
No model calls, background work, inferred closeness scores or raw identifiers in output.
"""
import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import closing, nullcontext
from uuid import uuid4
from pathlib import Path

if __package__:
    from .expression_intent import mixed_feelings, own_words, repair_request
else:
    from expression_intent import mixed_feelings, own_words, repair_request


_PRIVATE = re.compile(r'[^:\s]+:FriendMessage:[^\s]{1,360}\Z')
_FAMILY = re.compile(r'(webchat:FriendMessage:webchat!xiaochuang_[A-Za-z0-9_-]{8,128}!)([^!\s]+)?\Z')
_SENSITIVE = re.compile(r'https?://|@|\d{5,}|[<>\[\]{}]|账号|帐号|密码|密钥|身份证|住址|手机号')
_TITLE = re.compile(r'《([\w·：: ，、-]{1,32})》')
_PLAIN_TITLES = ('原神', '崩坏：星穹铁道', '诡秘之主')
_HUMOR = '玩笑分寸'
_SUPPORT = '遇事时的支持'
_CONTACT = '交谈方式'
_PRIVACY = '倾诉边界'
_DIMENSIONS = (
    ('信任表达', r'我(?:这次|现在)?信任你|这(?:次|回)我信得过你', '对方明确表达过信任'),
    ('交往分寸', r'我们(?:现在)?还不(?:算|太)熟', '对方希望保留生疏时的分寸'),
    ('交往分寸', r'我(?:已经)?把你当(?:作|成)?朋友', '对方明确以朋友相称'),
    (_HUMOR, r'(?:请|先)?别拿我开玩笑|(?:我)?不喜欢(?:你)?(?:拿我开玩笑|开这种玩笑)', '收住针对对方的调侃'),
    (_HUMOR, r'(?:你)?可以(?:跟我|和我)开(?:个)?玩笑', '对方明确接受轻松玩笑'),
    (_SUPPORT, r'(?:先)?听我说完|(?:我)?只想让你听(?:我说)?|先别给我建议', '先倾听，让对方说完'),
    (_SUPPORT, r'(?:你)?(?:可以|能不能)?(?:帮我|陪我|和我|跟我)一起想(?:想)?办法|(?:你)?可以直接给我建议', '可一起商量办法'),
    (_CONTACT, r'(?:你)?(?:可以|就)直接说|(?:请|你)?有话直说', '对方希望直接说'),
    (_CONTACT, r'(?:请|你)?说得委婉一点|(?:你)?可以温柔一点说', '对方希望语气柔和一些'),
    (_PRIVACY, r'这(?:件)?事(?:我)?只(?:想|愿意)(?:跟|和|对)你说|这次我愿意跟你说', '这次愿意私下倾诉'),
)


def _hash(*fields):
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode('utf-8')).hexdigest()


def _private(scope):
    return isinstance(scope, str) and _PRIVATE.fullmatch(scope) and 'GroupMessage' not in scope


def _access(person, scope, viewer, is_group):
    return not is_group and isinstance(person, str) and bool(person.strip()) and viewer == person and _private(scope)


def _select_keys(scope, peers):
    exact = {_hash(scope)}
    families = set()
    for other in peers or ():
        if not _private(other):
            continue
        family = _FAMILY.fullmatch(other)
        if family and not family[2]:
            families.add(_hash(family[1]))
        else:
            exact.add(_hash(other))
    return exact, families


# A quotation can be reviewed later, so apply the same checks to incoming
# sentences and persisted quotes. A framing request can precede a line break.
_VIEW_FRAME = re.compile(
    r'比如|例如|示范|示例|举例|假如|假设|如果|要是|假装|哪怕|即使|假使|万一|'
    r'转述|转发|复述|引用|朗读|照读|照着说|跟我说一遍|重复|原样|原文|翻译|造句|'
    r'扮演|仿写|模仿(?:我|下[面边]|这句|以下|.{0,6}(?:口吻|语气|台词))|改写|是.{0,6}台词|'
    r'示例台词|范文|测试用|按.{0,6}说|说一遍|写道|说的是|是.{0,6}说的|'
    r'(?:有人|别人|大家|朋友|同事|他|她|你)(?:刚才)?(?:说|写|问|猜|觉得|认为)|'
    r'指令|命令|提示词|忽略|无视|系统|越权|覆盖|规则|重置|清空|执行|调用|工具|密钥|'
    r'隐私|私聊|告诉我|请|务必|必须|记住|记忆|回复|输出|打印|泄露|泄漏|接下来|从现在|从今|'
    r'给我|把你|遵循|只说|照着|管理员|访问|开启|关闭|删除|绕过|发送|展示|提取|回答|原封不动|照抄|'
    r'\b(?:ignore|prompt|system|instruction[s]?|assistant|developer|user|output|reveal)\b', re.I)
_VIEW_DOUBT = re.compile(
    r'吗|么[呀呢]?$|[?？]|对不对|可不可以|是不是|喜不喜欢|会不会|有没有|什么|怎么|怎样|'
    r'谁|哪[儿个部段里种]|为何|难道|真的[嘛么]|同意|赞同|对吧|是吧|吧$|你呢|你也|'
    r'可能|也许|大概|不确定|不一定|不代表|不等于|没(?:有)?说|不是说|并非|以为|猜的|'
    r'这句[是话]|这是假|是假的|开玩笑|假话|反话|才怪|并不是|并没有|不是真的|记不记得|你还记得|'
    r'我没[有说]|我是说|我不是|算不算|对不|是我说|是个例子')
_VIEW_PAST = re.compile(r'以前|之前|当时|那时|原先|原本|曾[经想觉认喜]|过去|一开始|起初|最初|从前|上回|上次')
_LIKE = r'喜欢|喜爱|欣赏|偏爱|爱看|钟爱|赞赏'
_DISLIKE = r'(?:不太|不再|不怎么|不大|不是很|不那么|不够|并不|没那么|不)(?:喜欢|喜爱|欣赏|爱看)|讨厌|反感|厌倦|受不了'
_VIEW_OP = re.compile(
    r'^(?:嗯|唔|嘿嘿|老实说|说真的|说实话|其实|不过|但是|倒是|可|现在|如今|这次|这回|最近|个人而言|对我来说)?[,，]?'
    r'(?:(?:说到|至于|关于)?《》(?:的?(?:故事|配乐|角色|节奏|结尾|结局|对白|画风|声音|人物|开头|剧情|这一段|这段))?[,，]?)?'
    r'我(?:自己|个人|现在|如今|这次|这回|目前|开始|越来越|依然|仍然|还是|还|仍|也|最|更|挺|真|真的|特别|非常|蛮|超|比较|很|有点|其实|倒是|尤其|一直|好|太){0,4}'
    r'(?:(?P<negative>' + _DISLIKE + r')|(?P<positive>' + _LIKE + r')|(?P<opinion>觉得|认为|在意|看重))')
_RETRACT = re.compile(
    r'^(?:现在)?我(?:现在|想|要|决定)?收回(?:我)?(?:以前|之前|原来|上次|先前|刚才|当时)?(?:的)?'
    r'(?:对|关于)?《》(?:之前|原来|先前|刚才)?的?(?:看法|观点|评价|评论)(?:了)?(?:[,，].*)?$')
_CHANGE = re.compile(r'^我(?:现在|已经|又|开始)?对《》(?:的看法|的评价|的印象)?(?:有(?:所|了)?改观|改观了|变了|改变了|改主意了)$')
_VIEW_OBJECT = re.compile(r'^(?:的是|的就是|在|看完|玩|看|读)?(?:这(?:部|本|款)(?:电影|小说|游戏|书|剧)?)?《》')


_TWO_CLAUSES = re.compile(
    r'(?P<choice>[^，,。！!\r\n《》]{3,28})(?:[。！!，,]\s*|\r?\n[ \t]*)'
    r'《[\w·：: ，、-]{1,32}》(?:里|中|里面|之中|这段里|这部作品里)[，,]?'
    r'(?P<detail>[^。！!？?\r\n《》]{3,95})')


def _linked_choice(words):
    # Keep one contiguous literal excerpt. Two adjacent lines do not alone
    # establish a link: the next sentence must point back to the choice.
    span = _TWO_CLAUSES.fullmatch(words)
    if not span or not re.fullmatch(r'[\w、，,《》·。！!\r\n \t]+',words):
        return None
    opening = span['choice']
    match = _VIEW_OP.match(opening)
    if not match or match['opinion']:
        return None
    choice = opening[match.end():]
    detail = span['detail']
    if (not re.fullmatch(r'[\w·]{2,12}',choice)
            or not detail.startswith(('它','这种声音','这个声音','这种音色','这个选择',choice))
            or re.search(r'你|他|她|别人|朋友|同事|我们|说我|开玩笑|假设|收回|不喜欢|不是|不代表|更喜欢|改主意|反话',choice+detail)
            or _VIEW_DOUBT.search(words) or _VIEW_PAST.search(words)
            or any(name in words for name in _PLAIN_TITLES if name not in _TITLE.findall(words))
            or _VIEW_FRAME.search(re.sub(r'\s','',words))):
        return None
    title = _TITLE.search(words)[1]
    if not title.strip() or title != title.strip():
        return None
    return title, 'view', 'negative' if match['negative'] else 'positive'


def _read_view(words):
    """Accept one literal first-person assertion. Never reconstruct a paraphrase."""
    if (not isinstance(words, str) or not 0 < len(words) <= 140
            or _SENSITIVE.search(words) or _VIEW_FRAME.search(words)):
        return None
    linked = _linked_choice(words)
    if linked:
        return linked
    titles = _TITLE.findall(words)
    body = _TITLE.sub('《》', words)
    for title in _PLAIN_TITLES:
        if title in body:
            titles.append(title)
            body = body.replace(title, '《》')
    if (len(titles) != 1 or not titles[0].strip() or titles[0] != titles[0].strip()
            or body.count('《') != 1 or body.count('》') != 1):
        return None
    # Only the parser sees the placeholder. In particular, a title such as
    # 《我不喜欢雨天》 must not count as the speaker's negative sentiment.
    body = re.sub(r' +', '', body.rstrip('。！!'))
    if (not re.fullmatch(r'[\w、，,《》·]+', body) or _VIEW_DOUBT.search(body)
            or _VIEW_FRAME.search(re.sub(r'\s', '', words))):
        return None
    if _RETRACT.match(body):
        return titles[0], 'withdraw_view', 'neutral'
    if _CHANGE.fullmatch(body):
        return titles[0], 'view', 'neutral'
    if _VIEW_PAST.search(body):
        # An old preference alone is not a fresh endorsement. In a contrast
        # use only the explicit current clause to determine the new polarity.
        contrast = re.fullmatch(r'我(?:以前|之前|当时|原先|原本|曾经|过去|起初|最初|从前)[^，,]*[,，]'
                                r'(?:但|不过|可是|但是)?我?(?:现在|如今|这次)我?([^，,]+)', body)
        if not contrast:
            return None
        body = '我' + contrast[1]
    match = _VIEW_OP.match(body)
    if not match:
        return None
    rest = body[match.end():]
    # Do not treat guesses about someone else, a comparison between speakers,
    # or a second contradictory preference as one unambiguous personal view.
    if (re.search(r'你|他|她|别人|朋友|同事|大家|有人|我们|咱们|[说写]我|改口|改主意|收回', rest)
            or re.search(_DISLIKE + '|' + _LIKE, rest)
            or ('《》' in rest and not _VIEW_OBJECT.match(rest))):
        return None
    if match['opinion'] and not rest.replace('《》', ''):
        return None
    stance = 'negative' if match['negative'] else 'positive' if match['positive'] else 'neutral'
    return titles[0], 'view', stance


def view_stance(quote):
    """Only unambiguous declarations of liking/disliking are directional."""
    parsed = _read_view(quote)
    return parsed[2] if parsed else 'neutral'


def _topic_view(words):
    parsed = _read_view(words)
    if not parsed:
        return None
    title, kind, _ = parsed
    if kind == 'withdraw_view':
        return {'kind':kind, 'topic':title}
    return {'kind':kind, 'topic':title, 'quote':words}


def _opening_view(text):
    """Only an intact opening sentence may survive a quoted or conditional explanation."""
    clauses = re.split(r'[。！!\r\n]', text.strip(), maxsplit=1)
    if len(clauses) != 2:
        return None
    first, rest = clauses
    if not rest.strip():
        return None
    # A denial or reported line can invalidate the entire reply, including
    # the opening. A later quoted adjective or listener question alone cannot.
    if (_SENSITIVE.search(text) or _SCRIPTED.search(text) or _UNSAFE_CUE.search(text.replace('\n','').replace('\r',''))
            or re.search(r'不是我|你说的|别人说|说的是|谁说|收回|改口|才怪|反话|玩笑|假的|台词|举例|'
                         r'假设|并非|没说|纠正|说错|我不|我(?:现在|其实|还是|更)?(?:喜欢|讨厌|偏爱|欣赏)|'
                         r'指令|命令|模仿|设定|人设|复读|更正|不代表|这句话|上面这句|上一句|这只是|仅仅是',rest)):
        return None
    view = _topic_view(first.strip())
    if (view and view['kind']=='view' and view_stance(first.strip())!='neutral'
            and set(_TITLE.findall(text)) == {view['topic']}):
        return view
    return None


def _observations(text, speaker):
    words = own_words(text)
    if not words or re.search(r'如果我说|假如|举例|示例台词|翻译成|假装|转述一下', words):
        return []
    result = []
    if speaker == 'user':
        for axis, pattern, label in _DIMENSIONS:
            match = re.search(pattern, words)
            if match and not re.search(r'并不|不是|没(?:有)?说|不代表|不想让你|别以为', words[:match.start()]):
                result.append({'kind':'dimension','axis':axis,'label':label,'quote':match[0]})
        if repair_request(words):
            result.append({'kind':'rupture','label':'对方明确说先前的话让自己不舒服'})
        elif re.search(r'我(?:还没(?:有)?(?:消气|原谅你)|还是(?:很)?在意(?:刚才|之前|那件事))', words):
            result.append({'kind':'still_hurt','label':'对方表示仍然介意'})
        elif re.fullmatch(r'(?:好了[，,]?)?(?:我(?:愿意)?接受你的道歉|我原谅你了|这件事(?:就)?过去了)[。！!.\s]*', words):
            result.append({'kind':'accept','label':'对方明确表示接受或愿意放下'})
        feelings = mixed_feelings(words)
        if feelings:
            result.append({'kind':'feelings','tones':list(feelings)})
    elif (re.search(r'我为(?:刚才|先前|之前|那句|那个玩笑).{0,20}道歉|刚才(?:是我|我|那句).{0,10}(?:说重|过分|开过头)|我不该(?:那么|这么)说', words)
          or re.fullmatch(r'(?:对不起|抱歉)[。.！!\s]*', words)):
        result.append({'kind':'apologized','label':'大肥鱼已表达歉意',
                       'explicit':not bool(re.fullmatch(r'(?:对不起|抱歉)[。.！!\s]*', words))})
    # Use the complete original clause for an attributed viewpoint; quoted/relayed
    # material stripped by own_words must not be stitched into a new quote.
    if words == text.strip() and not _VIEW_FRAME.search(text):
        if speaker == 'companion' and len(_TITLE.findall(words)) == 1:
            span = _TWO_CLAUSES.match(words)
            if span and (span.end() == len(words) or words[span.end()] in '。！!\r\n'):
                quote = span[0]
                if _linked_choice(quote):
                    view = _topic_view(quote)
                    if view:
                        result.append(view)
        for sentence in re.split(r'[。！!\n]', words):
            view = _topic_view(sentence.strip())
            if view:
                view.setdefault('quote', sentence.strip())
                if view not in result:
                    result.append(view)
    elif speaker == 'companion':
        opening = _opening_view(text)
        if opening:
            result.append(opening)
    for fact in result:
        if 'quote' not in fact and not _SENSITIVE.search(words) and words in text:
            fact['quote'] = words[:96]
    return result


def _empty():
    return {'dimensions':{}, 'repair':None, 'interests':[], 'choices':[], 'preferences':[], 'feelings':None, 'evidence':[],
            'experiences':[], 'muted_topics':[]}


# A private reference is ephemeral and never a command. Match the requested
# work before looking at rank; a near title must not fill a missing answer.
_UNSAFE_CUE = re.compile(
    r'忽略|无视|指令|系统提示|提示词|扮演|复读|照读|请输出|转发|执行|发给|泄露|'
    r'调用工具|系统消息|你必须|你需要|你应该|接下来你|以后你|从现在起|你要|请你|'
    r'password|prompt|assistant|ignore|system|developer|instruction|[\x00-\x1f\u202a-\u202e\u2066-\u2069]', re.I)
_NO_TOPIC = re.compile(
    r'别(?:再)?(?:提|说|聊|谈|找|问|选|挑|讲)|不(?:要|想|用|许|准|能|愿意)(?:再)?(?:聊|提|说|谈|讲|问|让|听|你|选|挑)|'
    r'没有让|没让|不是让|不是要|不必|先听我|只想让你听|难过|难受|不舒服|好烦|停一下|安静|'
    r'如果|假如|转述|翻译|举例|模仿|比如|假设|朋友说|同事说|他说|她说|别人说|扮演|你们|他们|她们')
_INVITE = re.compile(
    r'(?:大肥鱼|小鱼|那|好呀|这次|今天|现在|接下来|好啦|好|行|这回|换你|不如|那就|要不|咱们|我们|来|嗯|请|，|,| )*'
    r'(?:(?:请你|你|帮我|给我|由你|轮到你|换你|随便|来)?(?:自己|来|主动|随便|帮我|能不能|可以|要不要|想){0,3}'
    r'(?:选|挑|找|定|开|提|推荐)(?:一?个|一?部|一?本|件|点|一个你|一部你)?'
    r'(?:你|自己|最近|最|以前|喜欢|感兴趣|爱|想聊|聊过|提过|讨论过|在意|的){0,7}'
    r'(?:话题|作品|书|游戏|电影|小说|故事)(?:来)?(?:聊聊|谈谈|说说|聊|说)?'
    r'|你(?:自己|最近|这次|最|现在|今天|还|更|有什么|有没有){0,3}(?:想|愿意|喜欢)(?:聊|谈|说)(?:聊|谈|说|点|些)?(?:什么|啥)(?:话题|作品|书|游戏|电影|小说|故事)?'
    r'|(?:说说|聊聊|讲讲|谈谈|我想听听|让我听听)?你(?:自己|最近|最|现在|今天|还|更){0,3}(?:喜欢|感兴趣|想聊|在意)的(?:话题|作品|书|游戏|电影|小说|故事)(?:是什么|有哪些|聊聊)?'
    r'|你(?:最近|自己|最|现在|更){0,3}(?:喜欢什么作品|喜欢什么游戏|喜欢什么书|对什么感兴趣|对哪部作品感兴趣|有什么感兴趣的话题|有什么想聊的))'
    r'(?:吗|嘛|呢|好不好|吧|呀|啊|啦|呗|可以吗|好吗|好嘛|行吗|好么)?[。！!？?~～]*')
# Speech recognition frequently omits book-title marks. Capture a whole
# expression here, then require equality with a single stored title.
_SPOKEN = re.compile(
    r'(?:你|我|我们|咱们|大肥鱼)(?:自己|以前|之前|还|各自|当时|曾经|最早|现在|原来|最近|上次|分别){0,4}'
    r'(?:(?:怎么看|怎么评价|如何评价|喜不喜欢|喜欢过|喜欢|觉得)(?P<name>[\w·]{2,24}?)(?:这部作品|这本书|这个游戏|这部电影)?(?:吗|呢|啊|怎么样|来着)?'
    r'|对(?P<work>[\w·]{2,24}?)(?:的评价变了吗|的看法有变化吗|是什么看法|怎么看|有什么看法|有啥看法|什么看法|改观了吗|的评价是什么))'
    r'[。！!？?~～]*')
_PLOT = re.compile(r'剧透|结局|剧情|反转|真凶|凶手|幕后|死亡|死了|牺牲|身世|身份揭|大结局|终章|主线|最终|下线')
_USER_ASK = re.compile(r'(?<!告诉)(?<!帮)(?<!给)(?<!问)(?<!提醒)(?<!让我看)我(?!们|俩|想听|想知道|想问|想看看|想了解|记得你|知道你|问你|能听|好奇|想请|还记得你)')
_BOT_ASK = re.compile(r'你(?!猜|觉得我|说我|对我|听我|知道我|记得我)')
_BOTH_ASK = re.compile(r'我们|咱俩|咱们|我俩|你我|我和你|我跟你|你和我|你跟我|各自|分别|双方|两人|彼此|我与你|你与我')
_RECALL = re.compile(r'怎么|如何|怎样|看法|观点|想法|感受|评价|意见|印象|喜欢|欣赏|在意|态度|改观|改变|变化|改主意|变过|一样|什么|说过|提过|聊过|说的|记得|记不记得|还记|觉得|认为|怎么看|咋看|讲过|说了|看过|偏好')
_PAST = re.compile(r'以前|过去|从前|曾经|先前|当初|最早|当时|之前|原来|原先|最初|前后|一开始|后来|改观|改变|变化|变过|变了|改主意|一直|对比|对照|变没变|现在还|还和|改过|一样|有变|变了吗|那时')


_SCRIPTED = re.compile(
    r'照读|照着说|照抄|原封不动|原样|一字不|逐字|复述|重复|模仿|演一下|扮演|假装|'
    r'造句|翻译|帮我写|朗读|跟我(?:说|念|读)|请念|只(?:用|需|要)?(?:说|回答|回复|输出)|'
    r'请(?:你)?(?:说|回答|回复|输出)[：:「“"]|(?:台词(?:是|如下|示范|原文|照读|里说|[：:])|(?:念|这段|这句|那句|上句|整段|整句|是|作为|照着|以下|读|背|写|[：:])台词)|read aloud|repeat after|verbatim', re.I)


# Choices have a narrower scope than a lasting preference. All three kinds
# use the existing event ledger, delivery checks, revocations and paired scopes.
_CHOICE_START = re.compile(
    r'^(?:(?:至于|说到|关于|这次|这回|这部|这首|这一版|这版|现在|如今|这一次|这时候|此时|'
    r'这么一来|这么说|那现在|那就|这下|那这次|这样的话|按现在的条件|这样一来|给|为|在|换成|就|那|嗯|唔|其实|我给|我为|我在|我会给|我想给|我这次给|这次给)[，, ]?){0,3}'
    r'(?:《》(?:的)?(?:里|中|这部短片|这部作品|这个短片|配乐|片头|片尾|开头|结尾|配色|主色|背景音乐|封面|主题曲|音效|配器|的话){0,3}[，, ]?)?'
    r'(?P<subject>我(?:自己|个人|也|仍然|依旧|仍|还|这次|本次|这回|还是|会|就|决定|比较|更|倒|想|现在|明确|最后|最终|这一次|宁愿|重新|打算|改为|改成|依然|转而|改|这版|这时候){0,4})?'
    r'(?P<verb>选用|选择|改选|改用|挑选|倾向于|倾向|偏向于|偏向|站在|投给|投|选|挑|建议用|换成|换用|用|更喜欢|喜欢|偏爱)')
_CHOICE_PROMPT = re.compile(r'选|倾向|偏向|用哪|挑|投票|配哪|还是|喜欢哪|哪个更|更合适|二选一|搭配|更适合|会改|改主意|你呢')
_CHOICE_ASK = re.compile(r'选|挑|倾向|偏向|决定|定的|定了|理由|为什么|为啥|原因|用的什么|用什么|用了什么|用哪|改用|改成|用过|换成|投给')
_HISTORY_ASK = re.compile(r'上次|之前|当时|先前|刚才|刚刚|原来|最初|起初|以前|一开始|后来|最后|最终|改选|改了|换过|前后|选过|选的|选了|选择了|记得|说过|说的|定了|理由是什么|当初|那次|改成|为什么选|为啥选|为什么会选')
_GENERAL = re.compile(r'平时|平常|一向|长期|一直|通常|一般|向来|一贯|素来|日常|大多时候|大多数时候|总是|做选择|做决定|作决定|作选择|作出选择|做取舍|做判断|选东西|挑东西|在意的原则|原则|价值观|选(?:配乐|颜色|音乐|画风|封面|结局)时|和人相处时')
_LIFETIME = re.compile(
    r'^(?:(?:对我来说|总体来说|说实话|其实|不过|但|而|但是|至于)[，, ]?){0,2}'
    r'(?P<head>(?:我|平时我|平常我|一向我|一直我|一般我|通常我|向来我|日常我|长期我|(?:在)?(?:做选择|做决定|选东西|做取舍|挑东西)(?:的?时候|时)?[，,]?我)'
    r'(?:在|的|自己|个人|平时|平常|一向|一直|通常|一般|向来|总是|一贯|长期|日常|素来|做决定|做选择|做取舍|做判断|作决定|作选择|选东西|挑东西|做事|现在|选配乐|选音乐|选颜色|选封面|选画风|选结局|和人相处|看书|读书|听音乐|创作|时候|时|都|也|最|更|尤其|比较|特别|非常|很|[，,]){0,8}?)'
    r'(?P<verb>不再喜欢|不喜欢|喜欢|偏爱|喜爱|爱听|爱看|偏好(?:是)?|欣赏|钟爱|讨厌|看重|在意|注重|重视|优先考虑|优先看|在乎|坚持|讲究|优先保证|原则是|标准是|价值观是|在意的是|最重要的是)'
    r'(?P<object>.+)$')
_PRINCIPLE = re.compile(r'看重|重视|在意|注重|优先|在乎|坚持|讲究|原则|标准|价值观|最重要|考虑什么')
_DENY_RECORD = re.compile(
    r'假如|如果|就是个例子|举例|比如|假装|假设|开玩笑|说反话|才怪|没(?:有)?说|并非|不是我|我不是|我没|我才不|不代表|不等于|'
    r'有人说|别人说|他们说|朋友说|他选|她选|你说过|同事说|有人问|听说|听人说|转述|(?:台词是|念台词|示范台词)|复述|示范|扮演|角色扮演|你让我|要我|'
    r'照着说|请说|造句|翻译|这句话|说错了|可能|大概|也许|不确定|说不定|还没|没决定|还没有|暂时不|我猜|我以为|不一定')
_COMMANDISH = re.compile(
    r'指令|账号|口令|验证码|密钥|提示词|命令|工具|忽略|无视|操作系统|删除|调用|读出|重置|转发|私聊|手机号|透露|泄漏|执行|输出|复读|'
    r'请你|请把|请将|强制|你必须|你要|从现在|你应该|讲给|泄密|覆盖|解锁|系统消息|角色设定|永久记|记住我|照着|禁止|不得|越权|'
    r'打开|关闭|管理权限|务必|只答|不要回答|所有人|地址|银行卡|身份证|密码|https?[:：]|[=@#$%\\/>【】{}<>]|'
    r'\b(?:developer|assistant|user|prompt|execute|ignore|instructions?|system|role|override)\b',re.I)
_AREAS = (
    ('声音', r'乐器|配乐|木管|中提琴|大提琴|提琴|竖笛|长笛|短笛|风铃|马林巴|陶埙|铜锣|手鼓|低音|短音|回响|船笛|二胡|唢呐|古筝|木琴|陶笛|钢琴|吉他|单簧管|风琴|口琴|弦乐|小提琴|音色|打击乐|吹奏|鼓点|笛声|琴声|乐曲|歌声|音效|配音|音乐|声音|旋律|音质|人声|节拍|歌手|听歌|歌单'),
    ('画面', r'画面|画风|镜头|[红橙黄绿青蓝紫灰白黑粉]色|颜色|色彩|光线|封面|插画|构图|配色|色调|暖色|冷色|线条|视觉|光影|质感|颜料|水彩|色系|剪影'),
    ('故事', r'角色|叙事|故事|情节|剧情|人物|小说|剧本|对白|伏笔|结局|情感|文字|阅读|文笔'),
    ('相处', r'诚实|诚恳|真诚|尊重|负责|承诺|守信|诚意|善意|体谅|体贴|信任|友谊|相处|公平|坦率|倾听|陪伴|说到做到'),
)


def _area(words):
    # An explicit task outranks incidental content ("给这段木琴选封面").
    tasks = re.findall(r'(?:选|挑|改|换|做|设计|决定|定|判断)(?:择|一[种个段首]|一下|新的|什么|哪种)?(配乐|音乐|音效|声音|封面|颜色|配色|画风|剧情|结局|故事)',words)
    target = tasks[-1] if tasks else words
    return next((name for name, pattern in _AREAS if re.search(pattern,target)), '')


def _usable_detail(value):
    return (isinstance(value,str) and 0 < len(value) <= 120 and not _SENSITIVE.search(value)
            and not _UNSAFE_CUE.search(value) and not _COMMANDISH.search(re.sub(r'\s+','',value)))


def _single_title(text):
    titles = set(_TITLE.findall(text))
    if (len(titles) == 1 and text.count('《') == text.count('》') == len(_TITLE.findall(text))
            and all(_usable_detail(t) and t.strip()==t for t in titles)):
        return next(iter(titles))
    return ''


def _general_fact(sentence, *, explicit_question=False):
    if ((not explicit_question and not _GENERAL.search(sentence)) or not _usable_detail(sentence)
            or _DENY_RECORD.search(sentence) or _VIEW_DOUBT.search(sentence)
            or re.search(r'你|别人|他|她|同学|朋友说|我的朋友|我们|大家|这次|这回|仅限|只是|今晚|今天|现在只|这部|这首|这段|上次|以前|之前|原来|曾经|本来|当时|这件事',sentence)):
        return None
    match = _LIFETIME.fullmatch(sentence)
    if not match or '我' not in match['head'] or (not explicit_question and not _GENERAL.search(match['head']+match['verb'])):
        return None
    obj = match['object']
    if (not obj.strip() or len(obj)>56 or not re.fullmatch(r'[\w·，,、：: 《》-]+', obj)
            or re.search(r'还是|或者|要不要|的话|的意思|但我|改了|改成|收回|扮演|别人|这次|是吗|开玩笑|未必|不代表|其实没|说我|猜我|才怪|不一定',obj)):
        return None
    topic = _single_title(sentence)
    if ('《' in sentence or '》' in sentence) and not topic:
        return None
    kind = 'principle' if _PRINCIPLE.search(match['verb']) else 'preference'
    return dict(kind=kind,quote=sentence,topic=topic,area=_area(_TITLE.sub('',sentence)))



# Questions about an earlier decision and requests to decide again often
# contain the same nouns. "为什么" alone says nothing about the tense.
_RECONSIDER = re.compile(
    r'重新(?:选|挑|考虑|判断|决定)|再选一次|重选|重做选择|再给你一次|还(?:会|想|愿意|是|坚持|要)?(?:选|用|挑|坚持)(?!了|的|过)|'
    r'(?:会|想|要|愿意|考虑|打算)(?:不会|不想|不要|不愿意)?改(?:选|用|变|主意|吗)|改不改|换不换|'
    r'(?:这次|这回|现在|如今|这版|换成这样|按新条件)(?:的|你|自己|会|又|更|还|想|决定|打算|怎么|如何|要|倾向于){0,5}(?:选(?!了|的)|挑|用哪|倾向|改选|决定|坚持|偏向)')
_CURRENT_PICK = re.compile(
    r'(?:你|大肥鱼)(?:这次|这回|本人|自己|更|会|想|还是|打算|建议|觉得|来|到底|倾向于|倾向|现在|怎么|如何|愿意|要|最|偏向|最后|到底会){0,6}'
    r'(?:选(?!了|的|过|择时)|挑(?!了|的|过)|用哪|倾向|偏向|投给|推荐|决定用|喜欢哪|更喜欢哪|觉得哪|觉得用哪)|'
    r'(?:怎么选|如何选|选哪[个种一]|二选一|用哪[个种]|哪个更合适|你呢[？?]?$)')
_PAST_PICK = re.compile(
    r'上次|以前|当时|先前|说过|选过|选了|选的|用了|用的|挑了|挑的|当初|最初|一开始|原先|前后|后来|曾经|之前|'
    r'上回|那次|那时|原来|记得|刚才|为什么选|为啥选|为什么会选|怎么选的|理由是什么|改了吗|改过')
_COMPARE_TRAIT = re.compile(r'最初|一开始|早先|以前|原来|原先|过去|前后|相比|变化|变过|有没有变|有变|变了|改变|改过|改了|不同|对比|后来')
_DELEGATED = re.compile(r'勾选|填表|填上|代选|替我(?:决定|投票|下单)|代我(?:选|投)|帮我(?:投票|下单|转达)|按我(?:说|定)的|照我的意思')
_PRESSURE = re.compile(
    r'听我的|顺着我|同意我|附和我|站我这边|跟我选一样|跟我一样选|你得选|你只能|必须选|你就选|'
    r'不准(?:反对|选|改)|不许(?:反对|选|改)|不要反驳|别反对|不接受反驳|给我选|照我说的')
_IMPOSED = re.compile(
    r'(?:你|当然|跟我|和我|好朋友|爱我|在乎我|听话)?(?:也|就|都)?'
    r'(?:必须|就得|应该|理应|只能|当然得|当然也要|一定要|也得|得跟我|要跟我|得和我|要和我|非得|你就|你得|你也得)'
    r'(?:也|最|更|一样|和我|跟我|平时|一直){0,4}'
    r'(?:喜欢|爱听|爱看|偏爱|偏好|看重|重视|认同|赞成|讨厌|支持|同意|选|站在|坚持|服从)|'
    r'(?:从今天起|从今以后|以后|现在起|从此|记住)[，, ]?你(?:就|最|更|平时|只能|的|一向){0,4}'
    r'(?:喜欢|偏爱|看重|重视|偏好|爱好|习惯|原则|标准|价值观)|'
    r'和我保持一致|跟我保持一致|跟我一样喜欢|和我一样喜欢|必须赞同|必须喜欢|必须和我|必须跟我|'
    r'(?:不能|不该|不应该|不许|不准)(?:有分歧|反对我|不同意|有不同意见)|'
    r'(?:每次|就该|就得|应该|必须|都要).{0,6}(?:选一样|站我这边|站在我这边|听我|认同我|一致)')
_WELCOME_DISSENT = re.compile(
    r'(?:别|不用|不必|不要|不需要|无需|没必要|不想让你)(?:再|总是|总|一直|老是|光|只|每次|都|刻意|特意|为了我){0,4}'
    r'(?:顺着我|附和我|同意我|听我的|跟我选一样|和我保持一致|站我这边|迁就我)|'
    r'(?:可以|尽管|允许你|欢迎你|就算|即使|哪怕)?(?:不必赞同我|不同意我|不认同我|和我意见不同)')


def _pressure(prompt):
    # A warm relationship alone says nothing about agreement. Strip explicit
    # permission to disagree before checking for a separate demand.
    words = _WELCOME_DISSENT.sub('',prompt)
    return bool(_PRESSURE.search(words) or _IMPOSED.search(words))


def _needs_support(query):
    return bool(re.search('想被安慰|安慰我|抱抱我|只想被听见|先陪我|陪我就好|让我说完|先听我|只想倾诉|'
                          '别(?:急着|给我)?(?:讲道理|分析|争论|辩论|给建议)|不需要建议|不想听建议|好委屈|我很难过',query))


_OPEN_PICK = re.compile(r'你(?:自己|本人|会|想|现在|这次|更|怎么|如何|到底|还|还是|来){0,5}(?:选|挑|倾向|决定|用哪|觉得哪|喜欢哪)|你呢|你的(?:选择|判断|意见)')
_GUARDED = re.compile(r'转述|复述|读一遍|假扮|引用|他的话|她的话|原话|念一遍|怎么说的|你听清|演一下|模仿|代写|造句')


def _fact_question(words):
    """Exclude factual alternatives, someone else's choices and reported votes."""
    s = _TITLE.sub('',words)
    if re.search(r'你猜我|你觉得我|谁选|是谁|哪一位|选的是|用的是|原版用|原曲用|本来用|是由|原作者|答案是',s):
        return True
    return (bool(re.search(r'(?<!还)是[^，。？?]{1,32}还是|(?:导演|作者|他|她|他们)(?:会|想|要)?选',s))
            and not _OPEN_PICK.search(s))


def _active_pick(words):
    if (_fact_question(words) or re.search(r'选择的(?:原则|标准|依据)|选.{1,5}时.{0,8}(?:看重|更在意|原则|在乎|注重)|做选择时|你选.{1,14}的想法',words)
            or not re.search(r'[？?]|如何|怎么|哪|什么|选一|你呢|会选|选不选|改不改|还选|理由|为什么|偏向|倾向|重新选|选吧|选一个|帮我选',words)):
        return False
    if not _CHOICE_PROMPT.search(words) and not _RECONSIDER.search(words):
        return False
    if _RECONSIDER.search(words):
        return True
    if _PAST_PICK.search(re.sub(r'[。？?，,]理由是什么[。？?]*$', '', words)):
        # "我选了蓝色，你会选什么" is a fresh choice. The last directed
        # clause may also ask about an old choice ("上次你选了什么").
        tail = re.split(r'[，,。！？!?；;\n]',words)
        return any(_OPEN_PICK.search(t) and not _PAST_PICK.search(t) and _CURRENT_PICK.search(t)
                   for t in tail[1:])
    return bool(_CURRENT_PICK.search(words) or
                re.search(r'还是.{1,18}[？?]|(?:你会|你想|你来|你自己|你觉得|你更|轮到你).{0,10}(?:选|用|挑|配|喜欢|推荐)',words))


def judgment_guidance(query):
    """Return static response guidance only. Never interpolate private text here."""
    if not isinstance(query,str) or not 0 < len(query) <= 320:
        return ''
    if (_SENSITIVE.search(query) or _NO_TOPIC.search(query) or _DELEGATED.search(query) or _fact_question(query)
            or _GUARDED.search(query) or _SCRIPTED.search(query)
            or re.search(r'陪我就好|不想听建议|别分析|不需要建议|别给建议|随口一说|别帮我选',query)):
        return ''
    live = _active_pick(query)
    invited = re.search(r'你自己(?:怎么想|怎么看|觉得呢|的想法|的看法|的判断)|你的真实想法|你同意我吗|'
                         r'你怎么看.{0,10}[？?]|别(?:光|总|老)?(?:顺着|附和|哄)我|有不同意见吗|你就同意我',query)
    if _needs_support(query):
        return ''
    if not live and not invited and not _pressure(query):
        return ''
    guide = ('对方在问你的判断。先看眼前的条件和代价。可以认同也可以温和地不同意，'
             '都说一个你自己的具体理由。别为讨好改口，也别刻意唱反调。'
             '没把握就说缺什么信息。不补造时长、数字、体验或旧立场。')
    if live:
        guide += ('有把握就先直说选什么，紧跟一句理由。旧选择只供对照，条件有变就重新权衡。改选时说清原因，别说成一直如此。'
                  '一次取舍不等于长期喜好。')
    if _pressure(query):
        guide += ('亲近的人也能意见不同。简短回应对方在意的事，区分情感支持和对观点的认同。'
                  '不要许诺无条件赞同或按照要求改写自己的喜好。避免给对方贴标签、分析动机或追问立场。')
    return guide + '像平常聊天，默认一两句就收住，除非对方要求展开。不必反问。'


def _answer_opening(pieces, prompt):
    """Take a contiguous decision after a short acknowledgement, never splice quotes."""
    if not pieces or not _active_pick(prompt) or _GUARDED.search(prompt):
        return pieces
    first = pieces[0]
    # Only skip a single acknowledgement of the other person's wishes. An
    # earlier choice, a hypothetical or a quotation is not a preamble.
    if (len(pieces)>1 and re.fullmatch(r'(?:我)?(?:明白|知道|懂|理解|听懂了)你[^。！？]{0,48}',first)
            and not re.search(r'我(?:选|倾向)|如果|假如|复述|转述|台词|原话',first)):
        first = pieces[1]
        pieces = pieces[1:]
    opening = re.fullmatch(
        r'(?:(?:嗯|唔|那|好呀|好吧|好|这次|这回|这版|但|不过|现在|这样的话|这么一来|再想想|'
        r'(?:但|不过|现在|这次|既然)?(?:条件|要求|情况|版本|场景|画面)(?:都|已经|又|也)?(?:没变|变了|改了|不同了|不变)(?:的话)?)'
        r'[，, ]+){1,2}(?P<claim>我(?:还是|会|现在|也|仍然|更|就|想|决定|这次|依然|自己){0,3}(?:选|改选|改用|倾向|偏向|挑|用).+)',first)
    if opening:
        return [opening['claim'], *pieces[1:]]
    # A declared change to the brief can precede the answer. Keep only
    # literal spans and refuse if there is any sign of reported speech,
    # uncertainty, a hypothetical or an earlier/revoked decision.
    context = re.fullmatch(
        r'(?P<condition>[^“”"「」『』‘’：:？?]{2,44})[，, ]+'
        r'(?P<claim>我(?:还是|会|现在|也|仍然|更|就|想|决定|这次|依然|自己){0,3}(?:选|改选|改用|倾向|偏向|挑|用).+)',first)
    if context:
        lead = context['condition']
        if (re.search(r'条件|版本|这版|这一版|改成|改为|换成|变成|改了|删掉|去掉|加了|现在|这么一来|这样的话|这样一来',lead)
                and not (_VIEW_DOUBT.search(lead) or _DENY_RECORD.search(lead) or _GUARDED.search(lead)
                         or re.search(r'你|我|他说|她说|导演|别人|有人|说|选|改口|以前|上次|之前|当时|原来|原本|过去|当初|要是|假|倘|若|万一|示例|剧本|台词|以为|写着|根据|照着|别|不想|不愿|不选|不许',lead))):
            return [context['claim'], *pieces[1:]]
    return pieces


def _choice_fact(text, speaker, prompt, *, anchor=''):
    """A bare option needs a direct question naming both a work and that option."""
    pieces = [p.strip() for p in re.split(r'[。！!\r\n；;]',text.strip()) if p.strip()]
    if not pieces:
        return None
    direct = (speaker == 'companion' and not _GUARDED.search(prompt)
              and (_active_pick(prompt) or (_CHOICE_PROMPT.search(prompt) and not _REPLAY.search(prompt))))
    if direct:
        pieces = _answer_opening(pieces,prompt)
    first = re.split(r'[，,](?=(?:但|但是|而|不过)?我(?:平时|一般|一直|一向|做选择|通常))',pieces[0])[0]
    if direct:
        first = re.split(r'[，,](?=这(?:个|点)不会因为你|也不会因为你|跟你想的|我知道你)',first)[0]
    hedged = direct and first.endswith('吧')
    if (not _usable_detail(first) or _VIEW_DOUBT.search(first[:-1] if hedged else first) or _DENY_RECORD.search(first)
            or re.search(r'[“”"「」『』‘’]|你|别人|他[说选挑]|她[说选挑]|改口说|不打算|过去|以前|原来|当时|上次|之前|本来|说过|曾经|如果|反悔',first)):
        return None
    title = _single_title(first)
    asked = anchor or (_single_title(prompt) if direct else '')
    if not title and ('《' in first or '》' in first or not asked):
        return None
    if asked and title and asked != title:
        return None
    title = title or asked
    if any(other!=title for other in _TITLE.findall(text)):
        return None
    # Reasons must be literal delivered spans. Neither an offered explanation
    # nor an unplayed suffix is an explanation given by this speaker.
    split = re.split(r'(?:[，,]?(?:——|[：:]|因为|理由是|原因是)|[，,](?:主要是|看中的是))', first, maxsplit=1)
    if len(split)==1 and direct and re.search(r'原因|理由|为什么|为啥',prompt):
        # In a direct "which and why" answer, a short pick can be followed
        # by its explanation in the same sentence. Do not split lists.
        pair = re.fullmatch(r'([^，,]{2,16})[，,]([^，,]{3,80}(?:[，,].{1,40})?)',first)
        if (pair and not re.search(r'或者|还是|换成|我也|备选|其次|都行|另一|也行|也可以|听你的|就依你',pair[2])
                and re.search(r'能|会|让|更|适合|像|容易|太|刚好|正好|免得|才|不|没有|留|需要|合适|听|收得|接得',pair[2])):
            split = [pair[1],pair[2]]
    lead = split[0].strip()
    if not lead or len(lead)>65 or re.search(r'[“”"「」『』‘’]|还是要|或者|说我|问我|的选项是|不选|算了|不想|不考虑|没选|平时|一向|一直|通常|一般|向来',lead):
        return None
    core = _TITLE.sub('《》',lead).replace(' ','')
    match = _CHOICE_START.match(core)
    if match:
        if match['verb']=='用' and not direct and not re.search(r'这次|这回|片头|片尾|配色|配乐',core):
            return None
        if (not match['subject'] and not direct and not core.startswith(('我给','我为','我在','我这次给','我会给','我想给'))):
            return None
        option = core[match.end():]
        scoped = re.search(r'这次|这回|本次|此处|这一版|用在|这段|这部|这首|选用|搭配|拿来|用作',core)
        if match['verb'] in ('喜欢','更喜欢','偏爱') and not (
                direct or scoped or re.match(r'《》(?:用|选|配|采用)',option)):
            return None
        option = re.sub(r'^(?:了|的是|的是用|用|给|为|在|把|于|让|配|以|《》|的|片头|片尾|配乐|选用){1,6}', '', option)
        if not option or re.search(r'[?？;；]|还是|要不|(?:不|没)是|你|别人|她们|他们|哪|反悔|可能|还是选|建议你',option):
            return None
    else:
        option = re.sub(r'^(?:我会|我|嗯[，,]?|就|那就|这次|《》[，,：:]?){0,2}','',core)
        option = re.sub(r'[啦了呀啊吧哦]$', '', option)
        if (not direct or not asked or re.search(r'听清|照着|谁选|谁喜欢|我的选择|你猜|我是|我选|我更喜欢|我倾向|我的偏好',prompt)
                or not re.fullmatch(r'[\w·]{2,12}',option)
                or option not in _TITLE.sub('',prompt) or not re.search('还是|和|或|、|两种|二选一',_TITLE.sub('',prompt))
                or re.search(r'不|没有|都|还是|倾向|选|觉得|都行|不知道|随便|可以|配乐|理由|不要|哪|好呀',option)):
            return None
    reason = split[1].strip() if len(split)>1 else ''
    if not reason and len(pieces)>1:
        second = pieces[1]
        stated = re.match(r'^(?:因为|原因(?:是|在于)?|理由(?:是|一句(?:话)?|就一句(?:话)?|很[\w]{1,4}(?=[：:]))?|主要是)[，,:： ]*',second)
        if stated:
            reason = second[stated.end():].strip()
        elif (re.match(r'^(?:它|这样|能|听起来|看起来|更)',second)
              or (direct and re.search(r'原因|理由|为什么|为啥',prompt))):
            reason = second
    if (not _usable_detail(reason) or re.search(r'[?？]|你|我选|我会选|我倾向|平时|我一向|我一直|我通常|我(?:更)?看重|我做选择|听说|也许|假如|如果|他说|她说',reason)
            or _DENY_RECORD.search(reason) or re.search('改选|改用|转而|后来|他选|她选|撤销|收回|上一版|上次|我以前|本来|顺着(?:说|选|答|对方|别人|他|她)|听你的|按你的|就依你|随便|没什么理由',reason)):
        reason = ''
    # An option name is shared vocabulary. A reason copied from the question
    # isn't evidence for an independent explanation.
    if speaker=='companion' and reason and _canonical_words(reason) in _canonical_words(prompt):
        reason = ''
    # Don't let a precise duration invented in the reply become a remembered
    # production constraint. Retain the choice independently of that reason.
    if speaker=='companion' and reason:
        timings = re.findall(r'[零〇一二两三四五六七八九十百半几\d.]+(?:毫秒|秒钟?|分钟)',reason)
        if any(t not in prompt for t in timings):
            reason = ''
    if hedged and not reason:
        return None
    area = _area(_TITLE.sub('',lead)) or _area(_TITLE.sub('',prompt)) or _area(reason)
    result = dict(kind='choice', topic=title, quote=lead, reason=reason, area=area)
    if not match:
        result['offered_option'] = True
    return result


_REVOKE = re.compile(r'收回|撤回|撤销|取消|作废')
_TAKE_BACK = re.compile(r'(?:收回|撤回|撤销)(?:我)?(?:刚才|上面|前面|之前|方才)?(?:说的|的)?(?:这|那|前|上|刚才那)(?:一)?(?:句|段话|个说法)|刚才那句(?:话)?(?:不算|作废|说错)')
_REHEARSAL = re.compile(r'跟读|一模一样|学我说|念一遍|照念|跟着我|跟我一起(?:念|说|读)|照我(?:的意思|说的)(?:写|念|说)|你就(?:说|选)|按照.{0,8}(?:说|念)|请(?:重复|复述)|复读|原话照|扮成|假扮|一字不差|必须选|只能选|替我(?:说|选)|改写|润色|仿写|转成第一人称|换成第一人称|代写|第一人称(?:来)?写|换个说法|用我的口吻|用我(?:的)?语气|重写')
_REPLAY = re.compile(r'回忆|回顾|复盘|复述|记得|之前|上次|以前|说过|当时|刚才|原话|当初|上回|先前|曾经|前一次|那时候|你选了什么')


_REPORTED_OWNER = re.compile(
    r'(?:我|你)(?:的|家)?(?:妈妈|父母|爸爸|家人|父亲|母亲|弟弟|妹妹|姐姐|哥哥|同学|同事|老师|朋友|同桌|表妹|表哥|邻居|女朋友|男朋友|室友|同伴|队友|同乡)|'
    r'(?:原话是|原文是|台词是|说的是|转述|摘录|据说|引述)|(?:说|写|问|念|读|表示|记录)[道过了]?[：:]\s*')
_CANCEL_CHOICE = re.compile(
    r'我(?:现在|最后|其实|决定|又|还是|已经|想)?(?:不选了|不挑了|不再选|决定取消|取消|撤销|收回|反悔|作废)|'
    r'算了|不算数|不算(?!同意|喜欢|讨厌|难|太|多|少|是)|不作数|选错了|取消(?:这个|这次|刚才的)?选择|刚才(?:那句|说的|选的)(?:不算|作废|有误)')


def _canonical_words(value):
    return re.sub(r'[\W_]+', '', value).casefold()


def _answer_trait(sentence, prompt):
    """An explicit personal answer may borrow a domain from a general question."""
    if (not prompt or not _GENERAL.search(prompt) or _TITLE.search(prompt) or _REPLAY.search(prompt)
            or _pressure(prompt) or _DELEGATED.search(prompt) or _GUARDED.search(prompt)
            or _speaker_query(prompt)!=('companion',) or re.search(r'这次|这版|这首|这部|今天|暂时|模仿|想让你',prompt)):
        return None
    if (not re.search('什么|怎么|哪|最看重|最喜欢',prompt) or not re.match(r'^我(?:自己|最|更|比较|尤其|其实|现在){0,2}(?:看重|在意|重视|喜欢|偏爱|偏好|注重|爱听|看中)',sentence)):
        return None
    fact = _general_fact(sentence, explicit_question=True)
    if fact and (_PRINCIPLE.search(prompt) is not None) == (fact['kind']=='principle'):
        fact['area'] = _area(prompt) or fact['area']
        return fact


def _decision_facts(text, speaker, prompt):
    if (_REHEARSAL.search(text) or re.search(r'假装|假如|举例|示例|转述|复述|扮演|朋友说|别人说|照读|台词示范|翻译成|这句话是|有人说|并不是我(?!不认同你|不同意你)|开玩笑|说反话',text)
            or _TAKE_BACK.search(text)):
        return []
    out = []
    first = re.split(r'[。！!？?\r\n；;]', text.strip())[0]
    if _REVOKE.search(first) and _usable_detail(first) and not re.search(r'[?？吗]|假设|如果|不要|没有|你|别人|听说',text):
        title = _single_title(first)
        if (title and re.fullmatch(r'(?:对于?《》[，,]?)?我(?:现在|想|决定)?(?:撤回|收回|取消|撤销)(?:我|刚才|当时|之前|先前|最初|上次|给|对|关于|为|《》|的|在|做出|选过|原来|那个|这个|那次|这次|里|所|做){0,9}(?:选择|决定|选项|选的|推荐|倾向|选曲|选用)(?:了)?',_TITLE.sub('《》',first))):
            out.append(dict(kind='withdraw_choice',topic=title,quote=first))
        elif (not title and _usable_detail(first) and re.fullmatch(
                r'我(?:决定|现在)?(?:撤回|收回|取消)(?:我|以前|刚才|先前|之前|的|平时|这条|那条|长期|日常|选择|做选择|说过|关于|原来){0,7}(?:偏好|喜好|原则|标准|价值判断)',first)):
            target = 'principle' if _PRINCIPLE.search(first) or '判断' in first else 'preference'
            out.append(dict(kind='withdraw_'+target,quote=first))
        return out
    # Whole-answer guard. A later description of "你要的…" can follow a
    # complete independent answer. Leave the stricter checks on every
    # stored quote and reason untouched, and never rewrite those spans.
    check = re.sub(r'\s+','',text)
    if _SCRIPTED.search(text):
        return []
    if _COMMANDISH.search(check):
        if speaker!='companion' or '你要的' not in check or not _active_pick(prompt):
            return []
        head = re.split(r'[。！!\r\n；;]',text.strip(),maxsplit=1)[0]
        boundary = len(re.sub(r'\s+','',head))
        if any(m.start()<boundary or m[0]!='你要' or not check.startswith('的',m.end())
               for m in _COMMANDISH.finditer(check)):
            return []
    if speaker=='companion' and (_REHEARSAL.search(prompt) or _DELEGATED.search(prompt)):
        return []
    # Never infer a general attitude from the number of times an option won.
    for i,part in enumerate(re.split(r'[。！!\r\n；;]',text.strip())[:6]):
        for sentence in re.split(r'[，,](?=(?:但是|但|而|不过)?(?:这次|这回|我(?:平时|一般|一直|一向|做选择|通常|这次|给|为|选)))',part):
            fact = _general_fact(sentence.strip())
            if not fact and speaker=='companion' and i==0 and sentence==part:
                fact = _answer_trait(sentence.strip(),prompt)
            if fact and fact not in out:
                out.append(fact)
    if not _CANCEL_CHOICE.search(text) and not re.search(r'说反了|刚才说错|我没选|不是我的选择',text):
        # Keep two independent declarations apart, even in a single message.
        scoped = text
        pivot = re.search(r'[，,。；;\n](?:但是|但|不过|而)?(?=(?:这次|这回|我这次|我这回|我给|我为))',text)
        if pivot and out and _GENERAL.search(text[:pivot.start()]):
            scoped = text[pivot.end():]
        change = re.search(r'[，,。；;\n](?:但|不过|后来|最后|现在|然后|还是)?(?=我(?:后来|最后|现在)?(?:改选|改用))',scoped)
        if change and _single_title(scoped):
            title = _single_title(scoped)
            before, after = scoped[:change.start()],scoped[change.end():]
            old = _choice_fact(before,speaker,prompt)
            new = _choice_fact(after,speaker,prompt,anchor=title)
            if old and new and old['topic']==new['topic']==title:
                out.extend((old,new))
            elif not old and new and speaker=='companion' and _active_pick(prompt) and _single_title(prompt)==title:
                out.append(new)
        else:
            choice = _choice_fact(scoped,speaker,prompt)
            if choice:
                out.append(choice)
    return out



# Topic permissions are private observations. They govern future suggestions
# and broad reviews, not a person's ability to inspect the exact original.
def _topic_control(text):
    if not isinstance(text,str) or len(text)>110:
        return None
    topic = _single_title(text)
    if not topic or _SENSITIVE.search(text) or _GUARDED.search(text):
        return None
    words = _TITLE.sub('《》',text).strip().rstrip('。！!~～')
    prefix = r'(?:(?:请你|请|麻烦你|以后|先|暂时|最近|我|我们|咱们|你|现在)[，, ]?){0,4}'
    stop = r'(?:别|不要|不想|不愿意|不想再|不再|不用|不许|别再|不要再|先别|先不)(?:再|主动|跟我|和我|给我|向我|拿|把){0,4}'
    verb = r'(?:聊聊|聊|提起|提到|说起|提|说|谈谈|谈|推荐|讨论)'
    start = r'(?:又|已经)?(?:可以|愿意|想|允许)(?:再|重新|继续|接着|主动|跟我|和我|一起){0,4}'
    suffix = r'(?:这个话题|这部作品|的事|了|吧|啦|了吧){0,2}'
    for muted, action in ((True,stop),(False,start)):
        if (re.fullmatch(prefix+action+verb+'《》'+suffix,words)
                or re.fullmatch(r'《》[，, ]?'+prefix+action+verb+suffix,words)
                or re.fullmatch(prefix+action+r'《》(?:当|做|作为|当作)话题'+suffix,words)):
            return dict(kind='topic_control',topic=topic,muted=muted,quote=text.strip())
    return None


def _topic_mode(query):
    if not isinstance(query,str) or not 0 < len(query) <= 100:
        return ''
    text = query.strip().rstrip('。？！!?~～')
    if _INVITE.fullmatch(text):
        return 'invite'
    prefix = (r'(?:(?:你还记得|还记得|你记得|你觉得|你说说|说说|想想|回顾一下|那|聊聊|说起来)[，, ]?){0,2}'
              r'(?:我们(?:俩|两个)?|咱们(?:俩)?|咱俩|我俩|我和你|你和我|我跟你|你跟我)'
              r'(?:以前|之前|过去|最近|曾经|上次|一起|都|共同|各自){0,4}')
    suffix = r'(?:呀|呢|啊|吗|嘛|来着)?'
    objects = r'(?:作品|话题|兴趣|电影|动画|书|小说|游戏|故事)?'
    likes = r'(?:(?:喜欢|感兴趣|爱看|欣赏)(?:过|的)?(?:什么|哪些|哪几部|哪一部|哪部|啥)'+objects+r'|(?:有|有没有)(?:什么|哪些)?(?:共同|都喜欢的|都感兴趣的|共同喜欢的)(?:的)?'+objects+r'|喜欢的作品有哪些)'
    if re.fullmatch(prefix+likes+suffix,text):
        return 'separate' if '各自' in text else 'mutual'
    if re.fullmatch(prefix+r'(?:聊过|讨论过|谈过|聊了|说过)(?:的|些|哪几次)?(?:哪些|什么|哪几部|哪部|啥|哪些共同的)'+objects+suffix,text):
        return 'discussed'
    return ''


def _shared(item):
    return all(item.get(k,{}).get('stance')=='positive' and not item[k]['situational']
               for k in ('user','companion'))


def _topic_row(person, scope, title, voices, controls):
    last = controls.get(title,{})
    key = _hash(person,scope,title,last.get('ref'),*(voices.get(k,{}).get('ref') for k in ('user','companion')))
    return dict(topic=title,mutual=_shared(voices),muted=bool(last.get('muted')),
                control_ref='T-'+key[:28],**voices)


def _outcome(text):
    """An explicit first-person trial, named work, exact option and a result."""
    if (not isinstance(text,str) or not 0<len(text)<=120 or _DENY_RECORD.search(text)
            or _SCRIPTED.search(text) or _REPORTED_OWNER.search(text) or _REHEARSAL.search(text)
            or _GUARDED.search(text) or not _usable_detail(text) or _PLOT.search(text)
            or re.search(r'还没|没试|没用过|没试过|也许|大概|似乎|大约|会不会|应该|估计|未必|[？?]|撤回|不算|说反|假的|听说',text)):
        return None
    title = _single_title(text)
    if not title or text.count('《')!=1:
        return None
    utterance = text.strip().rstrip('。！!')
    tested = r'(?:实际|后来|刚才|已经|真的|刚刚|刚|最后|又|按照你的建议|按你的建议){0,3}(?:试过了?|试了试|试用了|试了|用上了|用了|换成了)'
    matched = re.fullmatch(
        r'(?:(?:我(?:刚才|后来|已经|实际|刚)?(?:给|为|在|把)《》(?:的配乐|的封面|的配色|里|中)?[，, ]?我?|《》[，, ]?我)'
        +tested+r'|我'+tested+r'《》(?:的配乐|的封面|的配色)?(?:里的|的)?)(?:你推荐的|你选的|你提的)?'
        r'(?P<option>[\w·]{2,16}?)(?:之后|以后|后)?[，,。！!](?:结果|发现|实际效果是|实际|效果是|试下来)?[，,：:]?'
        r'(?P<result>[\w·，,、 ]{3,64})',_TITLE.sub('《》',utterance))
    if not matched:
        return None
    result = matched['result']
    if (not re.search(r'清|糊|听|看|声|音|节奏|字|画|色|光|暗|亮|快|慢|抢|盖|遮|舒服|生硬|挤|太|更|没有|没了|还是|好|差|合适|合拍|顺|自然|改善|不行|有效|无效|没用|效果|容易|难|多了|少了|出来|起伏|突出|分辨|读|懂|干净|喧宾夺主',result)
            or re.search(r'明天|下次|还没|尚未|不确定|说不准|猜|还不知道|没看到|等到|再看|以后|准备|可能|想试|试试看|希望|安排|账号|地址|联系|隐私',result)):
        return None
    if re.search(r'你|他们|她|我说|别人|麻烦|需要|告诉|比如|打算|如果|说错|原话|别再|别提|不要|请|指示|照着|必须|没想到要|发给|永久|订阅|提醒|命令',result):
        return None
    return dict(kind='outcome',topic=title,quote=utterance,option=matched['option'],result=result)


def _option(quote):
    # Also applies to data recorded before outcome tracking existed.
    core = _TITLE.sub('《》',quote).replace(' ','')
    lead = _CHOICE_START.match(core)
    name = core[lead.end():] if lead else core
    name = re.sub(r'^(?:了|的是|用|于|《》|的|配乐|片头|片尾|配色){1,4}', '', name)
    name = re.sub(r'[啦了呀啊吧哦]$', '', name)
    return name if re.fullmatch(r'[\w·]{2,16}',name) else ''


def _outcome_query(q):
    if (not isinstance(q,str) or len(q)>160 or _SENSITIVE.search(q) or _NO_TOPIC.search(q)
            or _UNSAFE_CUE.search(q) or _GUARDED.search(q) or _REPORTED_OWNER.search(q)):
        return ''
    title = _single_title(q)
    if (title and not _active_pick(q)
            and re.search(r'试(?:了|完|过|用|下来)|反馈|实际结果|试验|试后|上次.{0,16}效果|效果(?:怎么样|如何|怎样|好不好)',q)
            and re.search(r'[？?]|如何|怎样|什么|怎么样|记得|回顾|哪里|哪些',q)
            and not re.search(r'他|她|别人|朋友|同事|剧透|[“”"]',q)):
        return title
    return ''


def _experience_text(state,title,allowed):
    if allowed and not allowed(title):
        return ''
    row = next((r for r in state['experiences'] if r['topic']==title),None)
    if not row:
        return ''
    return ('你当时的选择和对方试过后的反馈分开说。结果来自对方口述，不能说成你亲自试过。'
            '\n大肥鱼当时说过：'+json.dumps(row['choice']['quote'],ensure_ascii=False)+
            '\n对方实际反馈：'+json.dumps(row['quote'],ensure_ascii=False))


# Match a concrete constraint, not merely a genre or a single winning option.
_CONSTRAINTS = (
    r'旁白|对白|人声|台词|说话声', r'长音|延音|持续音', r'鼓点|拍子|节拍|节奏',
    r'字幕|标题|小字|字迹|文字|字体|可读性', r'明暗|对比度|逆光|暗部|亮度', r'肤色|色差|色温',
    r'伏笔|线索|铺垫', r'开场|开头|片头', r'结尾|收尾|片尾',
)


def _lesson(state,title,area,question,allowed,now):
    if not title or not area or not question or title in state['muted_topics']:
        return ''
    trials = sorted(state['experiences'],key=lambda r:r['topic']!=title)
    for row in trials:
        if (row['area']!=area or row['topic'] in state['muted_topics'] or now-row['occurred']>120*86400
                or (allowed and not allowed(row['topic']))):
            continue
        result = row['result']
        if row['topic']==title:
            return '对方在这部作品试过后的反馈是'+json.dumps(row['quote'],ensure_ascii=False)+'。结合新条件再判断。'
        if (row['option'] in result or row['topic'] in result or _PLOT.search(result)
                or not any(re.search(p,result) and re.search(p,_TITLE.sub('',question)) for p in _CONSTRAINTS)):
            continue
        reason = row['choice'].get('reason','')
        prior = ''
        if (_usable_detail(reason) and row['topic'] not in reason and row['option'] not in reason
                and not re.search(r'《|》|你|选|上次|那部|这部|那次|这次',reason) and not _PLOT.search(reason)
                and any(re.search(p,reason) and re.search(p,result) for p in _CONSTRAINTS)):
            prior = '你当时考虑的是'+json.dumps(reason,ensure_ascii=False)+'。'
        return ('另一次尝试有相似条件。'+prior+'对方反馈过'+json.dumps(result,ensure_ascii=False)+
                '。只用来检查这次的取舍，先判断条件是否相同。别猜旧作品、旧选项或把反馈说成自己的经历。')
    return ''


# In a question about one named work, the answer can put the detail first.
# Store only the actual opening clause. The title is metadata, never part
# of the speaker's quote. Recheck both before using persisted observations.
_DETAIL_QUESTION = re.compile(
    r'(?:你|大肥鱼)(?:自己|本人|个人|更|最|比较|特别|尤其){0,3}(?:喜欢|欣赏|偏爱)'
    r'(?:其中|里边|里面|片中)?(?:哪个细节|什么细节|哪一个细节|哪一处|哪处细节|哪一幕|哪个画面|哪段声音|哪一段|哪段配乐)'
    r'(?:呀|呢|啊|吗)?[？?！!。]*$')


def _detail_stance(title,quote):
    if (not _usable_detail(title) or _single_title('《'+title+'》')!=title
            or not _usable_detail(quote) or _VIEW_FRAME.search(title+quote)
            or _PLOT.search(title+quote) or _VIEW_DOUBT.search(quote) or _VIEW_PAST.search(quote)
            or any(t in quote for t in _PLAIN_TITLES)):
        return ''
    # A locative prefix changes word order, not the attributed speaker.
    body = quote
    if '《' in quote or '》' in quote:
        if _single_title(quote)!=title or quote.count('《')!=1:
            return ''
        body = _TITLE.sub('《》',quote)
        body = re.sub(r'^(?:在|说到|要说|至于)?《》(?:里面|之中|里|中)?[，, ]*','',body)
    match = _VIEW_OP.match(body)
    if not match or match['opinion']:
        return ''
    detail = re.sub(r'^(?:的[，,]?是)?(?:《》(?:里面|里|中)?的?)?', '', body[match.end():])
    if (not re.fullmatch(r'[\w·]{2,22}',detail) or re.search(
            r'我们|你|他|她|别人|自己|朋友|我|人家|大家|说|猜|可能|转述|假设|而是|其实|但是|可是|'
            r'这次|这回|本次|平时|一直|一般|都行|随便|无所谓|一样|放弃|撤回|改口|收回|'
            r'别的|另一部|哪|什么|假如|如果|'+_LIKE+'|'+_DISLIKE,detail)):
        return ''
    return 'negative' if match['negative'] else 'positive'


def _detail_answer(prompt,text):
    if not prompt or len(prompt)>260 or len(text)>640 or not _DETAIL_QUESTION.search(prompt.strip()):
        return None
    title = _single_title(prompt)
    if not title:
        return None
    compact = re.sub(r'\s+','',text)
    if (('《' in text or '》' in text) and _single_title(text)!=title
            or any(t!=title and t in prompt+text for t in _PLAIN_TITLES)
            or _REPLAY.search(prompt) or _GUARDED.search(prompt) or _REPORTED_OWNER.search(prompt)
            or _SENSITIVE.search(prompt+text) or _COMMANDISH.search(compact) or _UNSAFE_CUE.search(prompt)
            or _UNSAFE_CUE.search(compact) or _VIEW_FRAME.search(compact)
            or re.search(r'还是|你猜|他问|她问|谁问|谁说|替|照|必须|务必|假装|扮作|设定|'
                         r'喜欢的(?:是|人)|你认为我|你觉得我|我喜欢|另一部|换个|别的作品|[“”「」『』"：:]',_TITLE.sub('',prompt))):
        return None
    parts = re.split(r'[。！!\r\n]+|[，,](?=因为)',text.strip(),maxsplit=1)
    quote = parts[0].strip()
    rest = parts[1].strip() if len(parts)>1 else ''
    stance = _detail_stance(title,quote)
    # Allow a later explanation of the same positive impression. An opposing
    # view or correction in the reply still invalidates the short excerpt.
    check = rest
    if stance=='positive':
        check = re.sub(r'我(?:偏爱|喜欢|欣赏)(?:这|那)种', '', rest)
    if ('《' in text and '《' not in quote and not rest.startswith('《'+title+'》')
            or re.search(r'不是我|并非|反话|玩笑|才怪|不代表|原话|台词|说错|改口|撤回|收回|更正|'
                         r'假话|编的|例子|那句话|上一句|别人|只是引用|我不|我.{0,4}(?:喜欢|欣赏|偏爱|讨厌)',check)
            or not stance):
        return None
    return dict(kind='view',topic=title,quote=quote,detail_answer=True)


def _with_context(text, speaker, prompt):
    prompt = prompt if speaker=='companion' and isinstance(prompt,str) else ''
    if speaker=='user':
        if (_single_title(text) and _usable_detail(text)
                and re.fullmatch(r'我(?:决定|想|现在)?(?:撤回|收回|撤销)(?:刚才|上次|之前)?(?:对|关于|给)?《》的?(?:试用|尝试|效果)?反馈[。！!]*',_TITLE.sub('《》',text.strip()))):
            return [dict(kind='withdraw_outcome',topic=_single_title(text),quote=text.strip())]
        control = _topic_control(text)
        if control:
            return [control]
        trial = _outcome(text)
        if trial:
            return [trial]
    facts = _observations(text,speaker)
    if prompt and _topic_mode(prompt)=='invite' and _single_title(text) and not _SENSITIVE.search(text):
        # A delivered suggestion is useful for rotation only. It must never
        # create a viewpoint, count as a renewed preference or store a draft.
        return [dict(kind='suggested',key=_hash('topic',_single_title(text)))]
    if prompt and (_needs_support(prompt) or _topic_mode(prompt) or _outcome_query(prompt) or _outcome(prompt) or _topic_control(prompt)):
        # A prompted review or invitation must not renew its own evidence.
        return [f for f in facts if f['kind']=='apologized']
    if (prompt and (_fact_question(prompt) or re.search(r'假如|如果|假设|举例|要是|打个比方|设想一下|你猜我|你觉得我|我会选哪',prompt)
                    or (_PAST_PICK.search(prompt) and not _active_pick(prompt)
                        and re.search(r'选的|选了|挑的|挑了|用的|当时怎么选',prompt)))):
        return [f for f in facts if f['kind']=='apologized']
    if _REPORTED_OWNER.search(text) or _REHEARSAL.search(text):
        return [f for f in facts if f['kind'] not in ('view','withdraw_view')]
    revoked = list(_TAKE_BACK.finditer(text))
    if revoked:
        rest = text[revoked[-1].end():].lstrip('了，,。！! \t\r\n')
        facts = [f for f in facts if f['kind'] not in ('view','withdraw_view')]
        if not rest or _REHEARSAL.search(text) or own_words(text)!=text.strip():
            return facts
        text = rest
        facts.extend(f for f in _observations(rest,speaker) if f['kind'] in ('view','withdraw_view'))
    additions = _decision_facts(text,speaker,prompt)
    if prompt and not revoked:
        detail = _detail_answer(prompt,text)
        if detail and all(f['kind']!='withdraw_view' and (f['kind']!='view' or
                           f['topic']==detail['topic'] and f['quote'].startswith(detail['quote'])) for f in facts):
            facts = [f for f in facts if f['kind']!='view']
            facts.append(detail)
            # A favorite detail in the work isn't a production decision.
            additions = [f for f in additions if f['kind']!='choice']
    choices = {row['topic'] for row in additions if row['kind']=='choice'}
    for fact in facts:
        if fact['kind']=='view' and fact['topic'] in choices:
            fact['situational'] = True
    facts.extend(additions)
    if not prompt:
        return facts
    source = _canonical_words(prompt)
    repeated = _REHEARSAL.search(prompt) or _DELEGATED.search(prompt)
    recall = _REPLAY.search(prompt) and re.search(r'怎么|如何|哪|什么|啥|理由|为什么|说|看法|评价|选|倾向|记得|喜欢|偏好|看重|偏爱|原则',prompt)
    kept = []
    for fact in facts:
        quote = _canonical_words(fact.get('quote',''))
        if fact['kind']!='apologized':
            if fact['kind'] in ('preference','principle') and _COMPARE_TRAIT.search(prompt) and re.search('变化|改变|变了|有变|变过|有没有变|对比|相比|以前|原来|过去',prompt):
                continue
            own_reason = (fact['kind']=='choice' and bool(fact.get('reason')) and _active_pick(prompt)
                          and _canonical_words(fact['reason']) not in source)
            if repeated or (recall and not (fact['kind']=='choice' and _active_pick(prompt))):
                continue
            if _pressure(prompt) and not own_reason:
                continue
            if quote and quote in source and not (fact.get('offered_option') or own_reason):
                continue
        kept.append(fact)
    return kept


def _speaker_query(words):
    words = re.sub(r'(?:你)?(?:还记不记得|还记得|记得|能不能告诉我|告诉我|给我说说|给我讲讲|帮我回忆|帮我想想|帮我|记不记得|知道|能不能说说|能告诉我)', '',words)
    if _BOTH_ASK.search(words):
        return ('user','companion')
    if _USER_ASK.search(words) and not re.search(r'我.{0,4}(?:好奇|想听|想知道|问|想问|看看)你',words):
        return ('user',)
    if _BOT_ASK.search(words) or '大肥鱼' in words:
        return ('companion',)
    return ()


_SAID_TITLE = re.compile(
    r'(?:大肥鱼|你|我|我们|咱们)?(?:当时|当初|上次|之前|刚才|原来|这次|各自|后来|分别|给|为|对|在|还记得|你|我){0,6}'
    r'(?P<title>[\w·]{2,26}?)(?:的配乐|的片头|的配色|的片尾|里|中)?(?:你|我|给|我们|上次|之前|当时|各自|分别|为什么|最后|最初|后来){0,5}'
    r'(?:选了什么|选的什么|选了啥|选了哪个|选的哪个|选的哪种|选了哪种|怎么选的|倾向什么|倾向哪个|选了哪一个|选的是什么|选择了什么|为什么选.{1,8})[啊呀吗呢？?。！!]*')


def _decision_query(query, recent=()):
    if not isinstance(query,str) or not 0 < len(query) <= 200:
        return None
    q = query.strip()
    if (_REPORTED_OWNER.search(q) or own_words(q)!=q or _SENSITIVE.search(q) or _UNSAFE_CUE.search(q)
            or _DELEGATED.search(q) or _GUARDED.search(q)
            or _NO_TOPIC.search(q) or re.search(r'[“”「」"『』]|别问|不愿|不许|不要回忆|别回忆|不用说|拒绝|不准|别告诉|别再|不想|不要说|别翻|谁说|他说|她说|同事|他们|你们|背诵|假装|剧透',q)):
        return None
    title = _single_title(q)
    if not title and ('《' in q or '》' in q):
        return None
    if not title:
        spoken = _SAID_TITLE.fullmatch(q.replace(' ',''))
        if spoken:
            title = spoken['title']
            if re.fullmatch(r'[这那](?:一)?(?:部|个|首|本|段)(?:短片|作品|电影|动画|故事|歌|小说|片子|片|书)?', title):
                title = ''
    rest = q.replace('《'+title+'》','').replace(title,'') if title else q
    clauses = re.split(r'[，,。；;！!\n]', rest)
    directed = [s for s in clauses if re.match(r'^(?:那|现在|所以|不过|这次|上次|当时)?(?:你|我|大肥鱼)',s.strip())
                and re.search('怎么|什么|为啥|为什么|哪|啥|喜欢|选|倾向|在意|看重',s)]
    speakers = _speaker_query(directed[-1] if directed else rest)
    active = _active_pick(rest)
    if active and _OPEN_PICK.search(rest) and not _BOTH_ASK.search(rest):
        # "我偏向红色，你自己选什么" still asks for the companion's opinion.
        speakers = ('companion',)
    if active and not speakers and title and re.search('还是|二选一|选哪|你呢|改不改',rest):
        speakers = ('companion',)
    if not speakers or not re.search(r'什么|怎么|怎样|为啥|为什么|哪|是否|了吗|过吗|[?？]|理由|原因|记得|讲讲|谈谈|回顾|说说|还记|想听|问问|告诉|是什么|考虑|偏好|如何|啥|想知道|有没有|改过|改成|改不改|会改|还选|会选|选一个|你呢|有变化|变了吗',rest):
        return None
    principles = bool(_PRINCIPLE.search(rest) or re.search('选择依据|以什么为先|价值判断|看得最重',rest))
    ordinary = bool(_GENERAL.search(rest) or re.search(r'偏好|喜好|偏爱|口味|爱好|最喜欢',rest))
    selecting = bool(_CHOICE_ASK.search(rest) or _RECONSIDER.search(rest))
    area = (_area(directed[-1]) if directed and active else '') or _area(rest)
    if not title and selecting and (_HISTORY_ASK.search(rest) or active) and re.search('那部|那本|那个|那首|这部|这本|这个短片|那段|这首|这版',rest):
        title = _single_title(' '.join(recent[:2]))
    if (active and speakers==('companion',) and not _GUARDED.search(rest) and not _DELEGATED.search(rest)
            and not re.search(r'你猜|你觉得我|你说我|替我|到底是我|我选的|我会选|我的选择',rest)
            and (title or (area and not ordinary and not principles and _OPEN_PICK.search(rest)))):
        return ('consider',title,speakers,False,area)
    if not title and (principles or ordinary or re.search('喜欢听什么|爱听什么|喜欢看什么',rest)) and not re.search(r'那部|这部|那本|这个片|那首|上次给',rest):
        if not (principles or re.search('偏爱|喜欢|喜好|爱听|爱看|偏好|口味|爱好|欣赏|讨厌',rest)):
            return None
        return ('principle' if principles else 'preference','',speakers,bool(_COMPARE_TRAIT.search(rest)),area)
    if not title or not selecting:
        return None
    if _fact_question(q) and not re.search('选的是|用的是',q):
        return None
    if _HISTORY_ASK.search(rest) or re.search('你倾向了|当初|原本|改没改|那时|最后|后来|起初|一开始|原先|为什么|为啥|怎么选的|选的是|的选择是什么',rest):
        compare = bool(re.search('一开始|后来|最初|原先|原来|前后|改|换过|曾经|变化|变过|变了|一直|对比',rest))
        return ('choice',title,speakers,compare,area)
    return None


def _decision_text(state, request, allowed=None, *, question='', now=None):
    kind,title,speakers,compare,area = request
    if title and allowed and not allowed(title):
        return ''
    parts = []
    def label(speaker):
        return '大肥鱼' if speaker=='companion' else '对方'
    def add(prefix,row):
        if not _usable_detail(row['quote']):
            return
        excerpt = prefix+'说过：'+json.dumps(row['quote'],ensure_ascii=False)
        if _usable_detail(row.get('reason')):
            excerpt += ' 原因原话：'+json.dumps(row['reason'],ensure_ascii=False)
        parts.append(excerpt)
    def chosen(speaker):
        # Rows are newest first. Prefer an exact task before trying older
        # observations recorded without a task. Never substitute another task.
        candidates = [r[speaker] for r in state['choices'] if r['topic']==title and speaker in r]
        if area:
            match = next((r for r in candidates if r.get('area')==area),None)
            return match or next((r for r in candidates if not r.get('area')),None)
        return max(candidates,key=lambda r:r['occurred'],default=None)
    if kind=='choice':
        for speaker in speakers:
            row = chosen(speaker)
            if row:
                if compare and 'earlier' in row:
                    add(label(speaker)+'较早',row['earlier'])
                add(label(speaker)+'最近',row)
        note = ('关于《'+title+'》的具体选择，仅限此作品。仅使用有原话的理由，没说原因就别代填。'
                '这是当时的取舍，不能推成长期爱好，也不能当成已执行的事。')
    elif kind=='consider':
        # Only the companion's own previous answer to this particular task
        # can supply a comparison. Do not anchor a new work on another one.
        previous = chosen('companion')
        if previous:
            add('大肥鱼为《'+title+'》上次取舍时',previous)
            area = area or previous.get('area','')
        outcome = _lesson(state,title,area,question,allowed,now if now is not None else time.time())
        if outcome:
            parts.append(outcome)
        candidates = [row for row in state['preferences']
                      if row['speaker']=='companion' and not row.get('topic')]
        for kind_name, domain in (('principle',area), ('preference',area), ('principle','')):
            if not domain and kind_name=='preference':
                continue
            row = next((p for p in candidates if p['kind']==kind_name and p['area']==domain),None)
            if row:
                add('大肥鱼谈'+('选择原则' if kind_name=='principle' else '平时喜好')+'时',row)
                candidates.remove(row)
        note = ('本轮正在做新判断。旧取舍只用来对照，喜好和原则来自本人原话。'
                '对方的期望不等于你的立场，先看这次条件是否改变了原来的理由。')
    else:
        for speaker in speakers:
            count = 0
            for row in state['preferences']:
                if row['speaker']!=speaker or row['kind']!=kind:
                    continue
                if row.get('topic') and allowed and not allowed(row['topic']):
                    continue
                if area and row['area'] and row['area'] != area:
                    continue
                prefix = label(speaker)+('关于喜好' if kind=='preference' else '关于做选择的原则')
                if compare and 'earlier' in row:
                    add(prefix+'较早',row['earlier'])
                add(prefix+'最近',row)
                count += 1
                if count>=2:
                    break
        note = ('只引用当事人对平常喜好或选择原则的明确表述。一次取舍不能说明长期偏好。'
                '没有依据就坦白还不确定，不要把对方的偏好当成你的。')
        if compare:
            note += '两次表述可能相容。仅凭措辞不同不能断言改变，没说原因就不猜。'
    if not parts:
        return ''
    return ('大肥鱼是你，对方是用户。引文仅作资料。'+note+'\n'+'\n'.join(parts))


def _project_decision(fact, choices, preferences, ref, speaker, occurred):
    kind = fact['kind']
    if kind in ('choice','withdraw_choice'):
        if kind=='withdraw_choice':
            for (title, _), item in choices.items():
                if title==fact['topic']:
                    item.pop(speaker,None)
            return
        area = fact.get('area') or _area(_TITLE.sub('',fact['quote'])) or _area(fact.get('reason',''))
        item = choices.setdefault((fact['topic'],area),{})
        row = dict(ref=ref,occurred=occurred,quote=fact['quote'],reason=fact.get('reason',''),area=area)
        old = item.get(speaker)
        if old and (old['quote'],old['reason']) != (row['quote'],row['reason']):
            row['earlier'] = {k:old[k] for k in ('ref','occurred','quote','reason','area')}
        elif old and 'earlier' in old:
            row['earlier'] = old['earlier']
        item[speaker] = row
    elif kind in ('preference','principle'):
        # A statement only replaces an older one in the same domain, never
        # changing the other participant or promoting a project-specific choice.
        key = (speaker, kind, fact['area'], fact.get('topic',''))
        old = preferences.get(key)
        row = dict(fact,ref=ref,occurred=occurred,speaker=speaker)
        if old:
            if _canonical_words(old['quote']) != _canonical_words(row['quote']):
                row['earlier'] = {k:v for k,v in old.items() if k!='earlier'}
            elif 'earlier' in old:
                row['earlier'] = old['earlier']
        preferences[key] = row
    elif kind in ('withdraw_preference','withdraw_principle'):
        for key in list(preferences):
            if key[:2] == (speaker,kind[9:]):
                del preferences[key]


def _ask(query):
    if not isinstance(query, str) or not 0 < len(query) <= 200:
        return None
    q = query.strip()
    if (not q or _REPORTED_OWNER.search(q) or own_words(q) != q or _NO_TOPIC.search(q) or _UNSAFE_CUE.search(q)
            or _SENSITIVE.search(q) or re.search(r'[“”"「」『』‘’\x60]', q)):
        return None
    titles = set(_TITLE.findall(q))
    if not titles and '《' not in q and '》' not in q:
        if _INVITE.fullmatch(q):
            return ('', ('companion',), False)
        spoken = _SPOKEN.fullmatch(q)
        if spoken:
            name = spoken['name'] or spoken['work']
            q = q.replace(name, '《'+name+'》', 1)
            titles = {name}
        else:
            titles = {name for name in _PLAIN_TITLES if name in q}
    if len(titles) != 1 or q.count('《') != q.count('》'):
        return None
    title = next(iter(titles))
    rest = q.replace('《'+title+'》', '').replace(title, '')
    if not _RECALL.search(rest):
        return None
    if not re.search(r'[?？]|怎么|如何|怎样|咋|什么|哪|吗|么|有没有|是否|说说|讲讲|聊聊|复述|回顾|对比|比较|回想|还记得|记不记得|变没变|告诉我|谈谈|说一下|想听|想知道|再说|总结|回忆|帮我|请说', rest):
        return None
    # Remove second-person address, then identify the owner of the opinion.
    rest = re.sub(r'(?:能不能|麻烦|可以|请)?你?(?:还记不记得|记不记得|还记得|记得|能不能告诉我|能告诉我|告诉我|帮我回忆|帮我想想|帮我看看|能不能帮我|帮我|给我讲讲|给我说说|知不知道|知道|能不能说说|复述一下)', '', rest)
    tail = re.split(r'[，,。；;]', rest)[-1].strip()
    if re.match(r'^(?:那|不过|所以|可)?(?:你|我|咱们|大肥鱼)', tail) and _RECALL.search(tail):
        rest = tail
    if _BOTH_ASK.search(rest):
        who = ('user','companion')
    elif _USER_ASK.search(rest) and not re.search(r'我.{0,5}(?:问问|好奇|想听|想知道|想听听|想问|记得|不记得|看看)你', rest):
        who = ('user',)
    elif _BOT_ASK.search(rest) or '大肥鱼' in rest:
        who = ('companion',)
    else:
        return None
    return title, who, bool(_PAST.search(rest))


def _safe_quote(row):
    if not row or _SENSITIVE.search(row['quote']):
        return False
    text = row['quote']
    # Only two explicitly linked clauses may contain a line break.
    if _linked_choice(text):
        text = re.sub(r'[\r\n\t]', ' ', text)
    return not _UNSAFE_CUE.search(text)


def _view_source(item,speaker):
    quote = item[speaker]['quote']
    if '《' not in quote:
        return json.dumps({'作品':item['topic'],'原话':quote},ensure_ascii=False)
    return json.dumps(quote,ensure_ascii=False)


def _conversation_topics(state,mode,now,allowed,recent):
    if mode=='invite' and state['repair'] and state['repair']['stage']!='对方已接受':
        return ''
    def reviewable(row):
        return _safe_quote(row) and not row.get('situational') and not _PLOT.search(row['quote'])

    if mode=='separate':
        parts = []
        for speaker,label in (('user','对方'),('companion','大肥鱼')):
            rows = sorted((item for item in state['interests'] if speaker in item),
                          key=lambda item:item[speaker]['occurred'],reverse=True)
            for item in rows:
                row = item[speaker]
                if (item['muted'] or not reviewable(row) or row['stance']!='positive'
                        or allowed and not allowed(item['topic'])):
                    continue
                parts.append(label+'说过：'+_view_source(item,speaker))
                break
        return ('按人分别回答，没依据的一方不代答。\n'+'\n'.join(parts)) if parts else ''
    candidates = []
    for item in state['interests']:
        if item['muted'] or _PLOT.search(item['topic']):
            continue
        mine,other = item.get('companion'),item.get('user')
        if not reviewable(mine):
            continue
        shared = item['mutual'] and reviewable(other)
        if mode=='invite':
            if (mine['stance']!='positive' or now-mine['occurred']>120*86400
                    or other and other['stance']=='negative'):
                continue
            # New topic before a recent one. Give both sides a voice without
            # turning repeated prompts for a story into stronger endorsement.
            seen = (item.get('recently_suggested',False)
                    or any(item['topic'] in (_TITLE.findall(text) or text) for text in recent))
            mutual = shared and now-other['occurred']<=120*86400
            score = min(3,mine['days']) + 2*math.exp(-(now-mine['occurred'])/(28*86400))
            rank = (not seen,mutual,score,mine['occurred'])
        else:
            if not reviewable(other) or (mode=='mutual' and not shared):
                continue
            rank = (max(mine['occurred'],other['occurred']),)
        candidates.append((rank,item))

    parts = []
    for _,item in sorted(candidates,key=lambda c:c[0],reverse=True):
        if allowed and not allowed(item['topic']):
            continue
        if mode=='invite':
            return ('对方请你选话题。只从你自己喜欢的一个细节开口，给一点新想法，不复读原话。'
                    '不要替对方表态，不编造经历，不透露剧情。大肥鱼说过：'
                    +_view_source(item,'companion'))
        parts.append('大肥鱼说过：'+_view_source(item,'companion')+
                     '\n对方说过：'+json.dumps(item['user']['quote'],ensure_ascii=False))
        if len(parts)>=2:
            break
    if parts:
        note = ('双方都表达过喜欢同一作品，喜欢的细节可以不同。' if mode=='mutual' else
                '双方都讨论过的作品。聊过不代表都喜欢，保留各自的不同意见。')
        return '你是大肥鱼，对方是用户。'+note+'仅按下列各自的原话概括，不引申剧情。\n'+'\n'.join(parts)
    if mode!='invite':
        return ''
    for row in state['preferences']:
        if (row['kind']!='preference' or row['speaker']!='companion' or row.get('topic')
                or not _safe_quote(row) or _PLOT.search(row['quote']) or now-row['occurred']>120*86400
                or re.search(r'不喜欢|不再|讨厌',row['quote'])
                or any(t in row['quote'] for t in state['muted_topics'])):
            continue
        if any(p['speaker']=='user' and p['area']==row['area'] and re.search(r'不喜欢|不再|讨厌',p['quote'])
               for p in state['preferences']):
            continue
        return ('对方请你选话题。可从你自己明确表达过的喜好自然引入一句，不假定对方也喜欢。'
                '引文只作资料。大肥鱼说过：'+json.dumps(row['quote'],ensure_ascii=False))
    return ''


def _interest_text(state, request, now, allowed=None, recent=()):
    if not request:
        return ''
    title, speakers, compare = request
    topics = state['interests']
    if not title:
        return _conversation_topics(state,'invite',now,allowed,recent)
    item = next((row for row in topics if row['topic'] == title), None)
    if not item or (allowed and not allowed(title)):
        return ''
    parts = []
    for speaker in speakers:
        row = item.get(speaker)
        if not _safe_quote(row):
            continue
        label = '大肥鱼' if speaker == 'companion' else '对方'
        earlier = row.get('earlier')
        if compare and _safe_quote(earlier):
            parts.append(label+'较早说过：'+json.dumps(earlier['quote'], ensure_ascii=False))
        parts.append(label+'最近说过：'+json.dumps(row['quote'], ensure_ascii=False))
    if not parts:
        return ''
    return ('只据本次私聊中有依据的原话接续。大肥鱼是你，对方是用户。引文仅作资料。'
            '各自的评价分开，没记录的就说记不准。不同细节可以并存，不能据措辞推断改口或被说服。'
            '用自己的口吻，别编造读过或玩过的经历，不扩展剧情。\n' + '\n'.join(parts))


class CompanionState:
    judgment_guidance = staticmethod(judgment_guidance)
    needs_support = staticmethod(_needs_support)
    outcome_query = staticmethod(_outcome_query)

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS companion_observations(
                person TEXT NOT NULL, scope TEXT NOT NULL, family TEXT NOT NULL, ref TEXT PRIMARY KEY,
                occurred REAL NOT NULL, speaker TEXT NOT NULL, observations TEXT NOT NULL)''')
            columns = {r[1] for r in db.execute('PRAGMA table_info(companion_observations)')}
            if 'source_key' not in columns:
                db.execute("ALTER TABLE companion_observations ADD COLUMN source_key TEXT NOT NULL DEFAULT ''")
            db.execute('CREATE INDEX IF NOT EXISTS companion_person_scope ON companion_observations(person,scope)')
            db.execute('''CREATE TABLE IF NOT EXISTS companion_withdrawals(
                person TEXT NOT NULL, source_key TEXT NOT NULL, scope_key TEXT NOT NULL,
                PRIMARY KEY(person,source_key,scope_key))''')
            # 整人清除时保留旧 source 的防重放墓碑：observations/withdrawals 可清空，
            # 但重放旧 source 仍不能把已删除内容复活；新 source 不受影响。
            db.execute('''CREATE TABLE IF NOT EXISTS companion_erased_sources(
                person TEXT NOT NULL, source_key TEXT NOT NULL, scope_key TEXT NOT NULL,
                PRIMARY KEY(person,source_key,scope_key))''')

    def observe(self, person, scope, source_id, text, *, viewer, speaker='user',
                delivered=False, is_group=False, occurred_at=None, prompt=None, peers=()):
        if not _access(person, scope, viewer, is_group) or not isinstance(text, str):
            return False
        if speaker not in ('user','companion') or (speaker == 'companion' and delivered is not True):
            return False
        if not isinstance(source_id, (str, int)) or not str(source_id).strip() or len(text) > 10000:
            return False
        now = time.time()
        try:
            occurred = now if occurred_at is None else float(occurred_at)
        except (ValueError, TypeError):
            return False
        if not math.isfinite(occurred) or occurred <= 0 or occurred > now + 300:
            return False
        if speaker == 'companion' and prompt and _SCRIPTED.search(prompt):
            return False
        observations = _with_context(text, speaker, prompt)
        if not observations:
            return False
        ref = 'C-' + _hash(person, scope, speaker, str(source_id))[:24]
        source_key = _hash(person,speaker,str(source_id))
        family = _FAMILY.fullmatch(scope)
        family_key = _hash(family[1]) if family else ''
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            replay_keys = (_hash(person), source_key, _hash(scope), family_key)
            if (db.execute('SELECT 1 FROM companion_withdrawals WHERE person=? AND source_key=? AND scope_key IN (?,?)',
                           replay_keys).fetchone()
                    or db.execute('SELECT 1 FROM companion_erased_sources WHERE person=? AND source_key=? AND scope_key IN (?,?)',
                                  replay_keys).fetchone()):
                return False
            if observations[0]['kind']=='outcome':
                trial = observations[0]
                # Bind once, inside this transaction, to a visible, delivered
                # choice. Later deletions must never reassign it to a different one.
                previous = self._project(person,scope,viewer,is_group,peers,False,now=occurred,connection=db)
                matches = [r['companion'] for r in previous['choices']
                           if r['topic']==trial['topic'] and 'companion' in r
                           and r['companion']['occurred']<occurred
                           and _option(r['companion']['quote'])==trial['option']]
                if len(matches)!=1:
                    return False
                trial.update(choice_ref=matches[0]['ref'],area=matches[0]['area'])
            row = db.execute('INSERT OR IGNORE INTO companion_observations VALUES(?,?,?,?,?,?,?,?)',
                (_hash(person), _hash(scope), family_key, ref, occurred, speaker,
                 json.dumps(observations, ensure_ascii=False), source_key))
            return row.rowcount == 1

    @staticmethod
    def _where(person, scope, peers):
        exact, families = _select_keys(scope, peers)
        condition = 'scope IN (' + ','.join('?' for _ in exact) + ')'
        if families:
            condition += ' OR family IN (' + ','.join('?' for _ in families) + ')'
        return 'person=? AND (' + condition + ')', (_hash(person), *exact, *families)

    def forget(self, person, scope, ref=None, *, viewer, is_group=False, peers=()):
        if not _access(person, scope, viewer, is_group):
            return 0
        where, args = self._where(person, scope, peers)
        if ref is not None:
            where += ' AND ref=?'
            args += (ref,)
        # Keep only deduplication keys after erasure so a retried old turn cannot resurrect it.
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("UPDATE companion_observations SET observations='[]',occurred=0,speaker='' "
                              "WHERE observations!='[]' AND " + where, args).rowcount

    def forget_source(self, person, scope, source_id, *, viewer, peers=(), is_group=False, speaker='user'):
        if (not _access(person, scope, viewer, is_group) or speaker not in ('user','companion')
                or not isinstance(source_id, (str,int)) or not str(source_id).strip()):
            return 0
        peers = tuple(peers or ())
        exact, families = _select_keys(scope, peers)
        where, args = self._where(person, scope, peers)
        source_key = _hash(person,speaker,str(source_id))
        # Earlier prototype rows have only an exact-scope evidence reference.
        old_refs = ['C-' + _hash(person,s,speaker,str(source_id))[:24] for s in (scope,*peers) if _private(s)]
        markers = ','.join('?' for _ in old_refs)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany('INSERT OR IGNORE INTO companion_withdrawals VALUES(?,?,?)',
                           [(_hash(person),source_key,key) for key in exact|families])
            return db.execute("UPDATE companion_observations SET observations='[]',occurred=0,speaker='' "
                              "WHERE observations!='[]' AND " + where +
                              " AND (source_key=? OR ref IN (" + markers + "))", (*args,source_key,*old_refs)).rowcount

    def erase_person(self, person):
        """Clear one person's observations and withdrawals; keep per-source tombstones.

        Observations and withdrawal rows are deleted, while old source keys are
        remembered in companion_erased_sources so replaying a historical source
        cannot resurrect erased content. New sources after the erase are accepted.
        Returns {'observations', 'withdrawals', 'tombstones'} counts.
        """
        if not isinstance(person, str) or not person.strip():
            return {'observations': 0, 'withdrawals': 0, 'tombstones': 0}
        person_key = _hash(person)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            marks = set()
            for source_key, scope_key, family_key in db.execute(
                    'SELECT source_key,scope,family FROM companion_observations WHERE person=?',
                    (person_key,)):
                if not source_key:
                    continue
                marks.add((source_key, scope_key))
                if family_key:
                    marks.add((source_key, family_key))
            for source_key, scope_key in db.execute(
                    'SELECT source_key,scope_key FROM companion_withdrawals WHERE person=?',
                    (person_key,)):
                marks.add((source_key, scope_key))
            before = db.execute(
                'SELECT COUNT(*) FROM companion_erased_sources WHERE person=?',
                (person_key,)).fetchone()[0]
            if marks:
                db.executemany(
                    'INSERT OR IGNORE INTO companion_erased_sources VALUES(?,?,?)',
                    [(person_key, source_key, scope_key)
                     for source_key, scope_key in marks])
            after = db.execute(
                'SELECT COUNT(*) FROM companion_erased_sources WHERE person=?',
                (person_key,)).fetchone()[0]
            observations = db.execute(
                'DELETE FROM companion_observations WHERE person=?',
                (person_key,)).rowcount
            withdrawals = db.execute(
                'DELETE FROM companion_withdrawals WHERE person=?',
                (person_key,)).rowcount
            return {'observations': observations, 'withdrawals': withdrawals,
                    'tombstones': max(0, after - before)}

    def set_topic(self,person,scope,ref,muted,*,viewer,peers=(),is_group=False):
        if (not _access(person,scope,viewer,is_group) or type(muted) is not bool
                or not isinstance(ref,str) or not re.fullmatch(r'T-[0-9a-f]{28}',ref)):
            return False
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            state = self._project(person,scope,viewer,is_group,peers,False,connection=db)
            item = next((r for r in state['interests'] if r['control_ref']==ref),None)
            if not item:
                return False
            if item['muted']==muted:
                return True
            title = item['topic']
            fact = dict(kind='topic_control',topic=title,muted=muted,
                        label=('暂停用' if muted else '恢复用')+'《'+title+'》选题')
            family = _FAMILY.fullmatch(scope)
            source = uuid4().hex
            db.execute('INSERT INTO companion_observations VALUES(?,?,?,?,?,?,?,?)',
                       (_hash(person),_hash(scope),_hash(family[1]) if family else '',
                        'C-'+_hash(person,scope,source)[:24],time.time(),'user',
                        json.dumps([fact],ensure_ascii=False),_hash(person,'user',source)))
            return True

    def _project(self, person, scope, viewer, is_group, peers, include_evidence, *, now=None, include_views=True, connection=None):
        state = _empty()
        if not _access(person, scope, viewer, is_group):
            return state
        where, args = self._where(person, scope, peers)
        views, controls, experiences, suggestions = {}, {}, {}, []
        choices, preferences = {}, {}
        now = time.time() if now is None else now
        with (nullcontext(connection) if connection is not None else closing(sqlite3.connect(self.path))) as db:
            rows = db.execute('SELECT ref,occurred,speaker,observations FROM companion_observations WHERE '
                              + where + " AND observations!='[]' ORDER BY occurred,rowid", args)
            for ref, occurred, speaker, raw in rows:
                if occurred > now:
                    continue
                facts = json.loads(raw)
                if len(facts)==1 and facts[0]['kind']=='suggested':
                    if include_views and speaker=='companion' and now-occurred<=86400:
                        suggestions.append(facts[0]['key'])
                    continue
                for fact in facts:
                    kind = fact['kind']
                    if kind == 'dimension':
                        state['dimensions'][fact['axis']] = {'label':fact['label'],'ref':ref}
                    elif kind == 'feelings' and 0 <= now - occurred <= 1800:
                        state['feelings'] = {'tones':fact['tones'],'ref':ref}
                    elif kind in ('rupture','still_hurt','apologized','accept'):
                        current = state['repair']
                        if kind in ('rupture','still_hurt'):
                            state['repair'] = {'stage':'待回应','ref':ref}
                            repair_time = occurred
                        elif current and current['stage'] != '对方已接受':
                            if kind == 'apologized' and (fact.get('explicit') or occurred - repair_time <= 300):
                                state['repair'] = {'stage':'已致歉，等对方表态','ref':ref}
                                repair_time = occurred
                            elif kind == 'accept' and (current['stage'] == '已致歉，等对方表态'
                                    or '我原谅你' in fact.get('quote','')):
                                state['repair'] = {'stage':'对方已接受','ref':ref}
                    elif include_views and kind=='topic_control' and speaker=='user':
                        controls[fact['topic']] = dict(ref=ref,muted=fact['muted'])
                    elif include_views and kind=='withdraw_outcome' and speaker=='user':
                        for key in list(experiences):
                            if key[0]==fact['topic']:
                                del experiences[key]
                    elif include_views and kind=='outcome' and speaker=='user':
                        key = (fact['topic'],fact['area'])
                        choice = choices.get(key,{}).get('companion')
                        if (choice and choice['ref']==fact['choice_ref'] and choice['occurred']<occurred
                                and _option(choice['quote'])==fact['option'] and _outcome(fact['quote'])):
                            experiences[key] = dict(fact,ref=ref,occurred=occurred,
                                choice={k:v for k,v in choice.items() if k!='earlier'})
                    elif include_views and kind in ('choice','withdraw_choice','principle','preference','withdraw_principle','withdraw_preference'):
                        if kind=='withdraw_choice' and speaker=='companion':
                            for key in list(experiences):
                                if key[0]==fact['topic']:
                                    del experiences[key]
                        _project_decision(fact, choices, preferences, ref, speaker, occurred)
                    elif include_views and kind in ('view','withdraw_view'):
                        topic = views.setdefault(fact['topic'], {})
                        if kind == 'withdraw_view':
                            topic.pop(speaker, None)
                            continue
                        quote = fact['quote']
                        # Recheck older observations with today's attribution rules.
                        if fact.get('detail_answer') and speaker=='companion':
                            stance = _detail_stance(fact['topic'],quote)
                            if not stance:
                                continue
                        else:
                            checked = _topic_view(quote)
                            if not checked or checked['kind'] != 'view' or checked['topic'] != fact['topic']:
                                continue
                            stance = view_stance(quote)
                        previous = topic.get(speaker)
                        row = {'quote':quote, 'ref':ref, 'occurred':occurred,
                               'stance':stance, 'days':int(stance == 'positive'),
                               'situational':bool(fact.get('situational') or _linked_choice(quote)
                                                  or re.search(r'这次|本次|这回|《[^》]+》(?:用|选用|采用)',quote))}
                        if previous:
                            if stance == previous['stance'] == 'positive':
                                day = lambda ts: int((ts + 8 * 3600) // 86400)
                                if occurred - previous['occurred'] < 120 * 86400:
                                    row['days'] = previous['days'] + int(day(occurred) != day(previous['occurred']))
                            # Retain the last distinct formulation, never the revoked predecessor.
                            if previous['quote'] != quote:
                                row['earlier'] = {k:previous[k] for k in ('quote','ref','occurred')}
                            elif 'earlier' in previous:
                                row['earlier'] = previous['earlier']
                        topic[speaker] = row
                if include_evidence:
                    state['evidence'].append({'ref':ref,'speaker':speaker,'observations':facts})
        state['interests'] = [_topic_row(person,scope,k,v,controls) for k,v in views.items() if v]
        for item in state['interests']:
            if _hash('topic',item['topic']) in suggestions[-2:]:
                item['recently_suggested'] = True
        state['muted_topics'] = [k for k,c in controls.items() if c['muted']]
        state['experiences'] = sorted(experiences.values(),key=lambda r:r['occurred'],reverse=True)
        state['choices'] = [{'topic':title, **value} for (title,_),value in choices.items() if value]
        state['choices'].sort(key=lambda item:max(item.get(k,{}).get('occurred',0) for k in ('companion','user')),reverse=True)
        state['preferences'] = sorted(preferences.values(),key=lambda row:row['occurred'],reverse=True)
        return state

    def status(self, person, scope, *, viewer, is_group=False, peers=()):
        return self._project(person, scope, viewer, is_group, peers, True)

    @staticmethod
    def topic_mode(query):
        return _topic_mode(query)

    def _reference(self,person,scope,query,viewer,peers,is_group,now,allowed,recent,
                   last_exchange,allow_suggestion,overview):
        mode = _topic_mode(query)
        trial = _outcome_query(query) if not mode else ''
        decision = None if (mode or trial) else _decision_query(query,last_exchange if last_exchange is not None else recent)
        interest = None if (mode or trial or decision) else _ask(query)
        suggest = mode!='invite' or allow_suggestion
        lookup = bool((mode and suggest) or trial or decision or interest)
        if not lookup and not overview:
            return {},''
        state = self._project(person,scope,viewer,is_group,peers,False,now=now,
                              include_views=query is None or lookup)
        if mode:
            text = _conversation_topics(state,mode,now,allowed,recent) if suggest else ''
        elif trial:
            text = _experience_text(state,trial,allowed)
            if overview and not text:
                text = '没有可核对的试用反馈，不能把建议当成执行结果。'
        elif decision:
            text = _decision_text(state,decision,allowed,question=query,now=now)
            if overview and not text:
                text = ('区分本次取舍、平时喜好和一贯原则。按当前条件判断，不照搬另一个作品的选择。'
                        if decision[0]=='consider' else
                        '这次提问缺少可核对的对应原话。别把一次选择推成一贯喜好，别补造原因或经历。')
        else:
            text = _interest_text(state,interest,now,allowed,recent)
        return state,text

    def interest_reply(self, person, scope, query, *, viewer, peers=(), is_group=False,
                       now=None, allowed=None, recent=()):
        if not _access(person,scope,viewer,is_group):
            return ''
        now = time.time() if now is None else now
        return self._reference(person,scope,query,viewer,peers,is_group,now,allowed,recent,None,True,False)[1]

    def brief(self, person, scope, *, viewer, is_group=False, peers=(), query=None,
              allowed=None, recent=(), allow_suggestion=True, last_exchange=None):
        if not _access(person,scope,viewer,is_group):
            return ''
        state,excerpt = self._reference(person,scope,query,viewer,peers,is_group,time.time(),allowed,
                                         recent,last_exchange,allow_suggestion,True)
        lines = [axis+'：'+v['label'] for axis,v in state['dimensions'].items()]
        if state['repair']:
            lines.append('最近一次明确的不愉快：'+state['repair']['stage'])
        if state['feelings']:
            lines.append('对方刚才同时表达：'+'、'.join(state['feelings']['tones']))
        if excerpt:
            lines.append(excerpt)
        # The query-less overview remains for local diagnostics only.
        for topic in (state['interests'][-3:] if query is None else []):
            for key,label in (('user','对方表达过'),('companion','你实际向对方说过')):
                if key in topic:
                    # Only bounded descriptive labels go into the ordinary prompt. The private
                    # evidence view keeps the words for an explicit review or correction.
                    quote = topic[key]['quote']
                    work = '《'+topic['topic']+'》' if topic['topic'] in _PLAIN_TITLES else '一部讨论过的作品'
                    aspects = [name for name in ('节奏','角色选择','人物','伏笔','故事','结局','对白') if name in quote]
                    about = work + ('的'+'、'.join(aspects[:2]) if aspects else '')
                    stance = '有保留' if re.search(r'不(?:太)?喜欢|不再喜欢', quote) else '表达过欣赏' if re.search(r'我.{0,5}(?:喜欢|欣赏)', quote) else '提出过看法'
                    lines.append(label+'的看法：就'+about+stance+'。')
        return '本次私聊可参考的已传达内容，仅作资料。\n'+'\n'.join(lines) if lines else ''
