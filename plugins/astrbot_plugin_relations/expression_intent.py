"""Conservative cues shared by the character, style cards and room adapter."""
from __future__ import annotations

import re


if __package__:
    from .contact_preferences import contact_action, own_words
else:
    from contact_preferences import contact_action, own_words
_META = re.compile(r'什么意思|怎么回|翻译|举例|假如|如果|不是骂你|没骂你|别骂|不要骂|骂人')
_DIRECT_INSULT = re.compile(
    r'^(?:你(?:怎么这么|怎么那么|就是|真是|真|是|好|太|可真|这个)?(?:个|一个)?)?'
    r'(废物|垃圾|傻逼玩意|傻逼|蠢货|狗东西|滚|去死|闭嘴|脑残|笨|蠢|白痴|没用)(?:了|啊|呀|吧|哦)?$'
)
_DISTRESS = re.compile(r'难受|难过|委屈|撑不住|没考好|很失望|崩溃|不想活|想哭|焦虑|心烦|我(?:今天|现在|真的)?(?:很|好|有点)烦')
_JOY = re.compile(r'我(?:今天|现在|真的)?(?:很|好|特别)?开心|我.{0,6}赢了|终于.{0,8}(?:交完|交上去|做完|完成|通过)|太好了')


def mixed_feelings(text):
    """Only combine feelings voiced in this turn; avoid attributing quoted or hypothetical feelings."""
    words = own_words(text)
    if _META.search(words) or contact_action(text) in ('pause', 'stop'):
        return ()
    # Anchor feelings in a first-person clause (or an unambiguous omitted
    # subject). An observer mentioned later does not inherit the subject's mood.
    clauses = re.split(r'[。！？；，,;!?]+', words)
    voiced = []
    mine = False
    for part in (s.strip() for s in clauses if s.strip()):
        if re.match(r'^(?:可是|但是|其实|但|可|而|所以|现在|今天|刚才|这时)?我(?:自己)?(?!的(?:同事|同学|朋友|家人)|在记录|只是在|只负责|听说|转述)',part):
            mine = not re.search(r'(?:我(?:听|看到|看见|觉得|发现|知道|猜).{0,12}(?:他|她|别人|人家)|说[：:])',part)
        elif re.match(r'^(?:既|一边|一面|又|真|很|好|太|有点|特别|真的|非常|好像|又有点)?(?:期待|紧张|开心|高兴|担心|失落|欣喜|遗憾)',part):
            mine = True
        elif not re.match(r'^(?:也|又|却|但|还|不过|同时|一边|一面|可又|甚至|竟然)',part):
            mine = False
        if mine:
            voiced.append(part)
    words = '，'.join(voiced)
    words = re.sub(r'(?:并不|一点也不|没那么|没有|不再|不)(?:开心|高兴|欣喜|遗憾|紧张|担心|焦虑|难过|失落|委屈|期待)', '', words)
    cues = (
        ('开心', r'开心|高兴|欣喜|喜悦|终于.{0,8}(?:交上去|完成|通过)'),
        ('期待', r'我.{0,4}期待|又期待|既期待|一边期待'),
        ('担心', r'担心|紧张|忐忑|怕(?:出错|搞砸|没过|失败)'),
        ('失落', r'失落|难过|委屈|心酸|遗憾|惋惜'),
    )
    if re.search(r'(?:你|他|她|别人)(?:有点|很|也|还是)?(?:开心|高兴|紧张|担心|期待|失落|难过)', words):
        return ()
    found = tuple(label for label, pattern in cues if re.search(pattern, words))
    if len(found) > 1 and re.search(r'又|也|还|但|不过|一边|同时|既|却', words):
        return found
    return ()


def repair_request(text):
    words = own_words(text)
    if _META.search(words) or re.search(r'没(?:有)?伤到|没生气|没有生气', words):
        return False
    return bool(re.search(r'你(?:刚才|刚刚|上次)?(?:那句(?:话)?|说的(?:那句)?话|这么说|的玩笑).{0,12}(?:伤人|伤到我|让我.{0,3}(?:难受|不舒服|伤心))|你(?:刚才|刚刚)?(?:的)?玩笑开过头了', words))


def infer_intent(text):
    words = own_words(text)
    clauses = [part.strip() for part in re.split(r'[，。！？；、,!?;]+', words) if part.strip()]
    if _META.search(words):
        return 'neutral', ''
    boundary = contact_action(text)
    if boundary in ('pause','stop'):
        return 'pause', boundary
    if repair_request(text):
        return 'repair', ''
    if mixed_feelings(text):
        return 'comfort', ''
    if any(part in ('抱歉','对不起','我错了','刚才说重了','不该那么说') for part in clauses):
        return 'apology', ''
    setback = re.search(r'(?:交错|发错)(?:了)?(?:附件|文件|作业)|结果.{0,8}(?:没过|搞砸|失败)', words)
    if setback and not re.search(r'(?:没(?:有)?|不是|并未|不会)$', words[:setback.start()]):
        return 'comfort', ''
    if _DISTRESS.search(words) and not re.search(r'(?:不再|不|没有|没那么)(?:难受|难过|委屈|焦虑)', words):
        return 'comfort', ''
    for part in clauses:
        insult = _DIRECT_INSULT.fullmatch(part)
        if insult:
            return 'insult', insult[1]
    if re.search(r'累不累|早点睡|别太累|辛苦了|抱抱你|注意身体', words):
        return 'care', ''
    praise = re.search(r'(?:你(?:今天|这次)?(?:可真|真的|特别|真|很|好|太|也太|超)?(?:是个)?|^)(可爱|厉害|聪明|好看|优秀|棒极了|真棒)(?:呀|啊|啦|了|嘛)?(?:$|[！!。，,])',words)
    if praise or re.search(r'(?:我|好)喜欢你',words):
        return 'praise', praise[1] if praise else '喜欢'
    if _JOY.search(words) and not re.search(r'不开心|没赢|不太好',words):
        return 'celebrate', ''
    return 'neutral', ''


def window_expression(text, *, scene='friend', tier=''):
    """Staging suggestion for the room. The player owns execution/confirmation."""
    intent, _ = infer_intent(text)
    close = scene == 'owner' or (scene != 'group' and tier in ('regular','close','friend','familiar'))
    gestures = {
        'comfort': '安静听，轻轻点头',
        'pause': '安静待机，不追问',
        'celebrate': '笑着凑近一点' if close else '微笑点头',
        'praise': '弯起眼睛，得意地笑一下' if close else '微笑点头',
        'care': '露出轻松的笑意',
        'insult': '稍微退开，收住笑容',
        'apology': '放松肩膀，轻轻点头',
        'repair': '收住笑容，认真听对方说完',
    }
    result = {'intent': intent, 'gesture': gestures.get(intent, '自然待机')}
    tones = mixed_feelings(text)
    if tones:
        result.update(tones=list(tones), gesture='先轻轻点头，留一点停顿',
                      reply_hint='把对方同时说出的'+'和'.join(tones)+'都接住；留给对方选择接下来聊哪一面。')
    elif intent == 'repair':
        result['reply_hint'] = '就自己确实说过的那句回应，给对方留出表达的余地。'
    elif intent == 'comfort':
        result['reply_hint'] = '先陪对方把事情说完，可以问他想不想一起想办法。' if close else '先接住眼前这件事，尊重对方愿意说到哪里。'
    elif intent == 'celebrate':
        result['reply_hint'] = '可以跟着高兴一下，回应对方具体做成的事。' if close else '就这件好事道贺，让对方决定是否展开。'
    return result
