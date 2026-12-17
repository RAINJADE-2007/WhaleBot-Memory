"""Conservative local routing; no external calls or persistent chat text."""
import importlib.util,json,re,time
from pathlib import Path
if __package__:
 from .expression_intent import infer_intent, mixed_feelings, own_words
else:
 from expression_intent import infer_intent, mixed_feelings, own_words
ROOT=Path('/AstrBot/data/plugin_data/style_cards')
_cache=None
_state={}
def load():
 global _cache
 if _cache is None:
  cfg=json.loads((ROOT/'service.json').read_text(encoding='utf-8'))
  release=ROOT/cfg['release']
  spec=importlib.util.spec_from_file_location('dfy_style_selector_v5',release/'selector.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);_cache=m
 return _cache

def route(text,*,scope,relationship,now=None):
 now=time.monotonic() if now is None else now
 # Store only a conflict timestamp, not user text. Bound and expire cache.
 for k,v in list(_state.items()):
  if now-v>300:_state.pop(k,None)
 if len(_state)>512:_state.clear()
 prior=_state.get(scope);old=prior is not None and now-prior<=300
 opts=dict(relationship=relationship,context_tags=[],scene='normal',conflict_state='none',max_intensity=1,limit=2)
 t=own_words(text)
 intent, cue = infer_intent(text)
 if intent == 'pause':
  _state.pop(scope, None)
  opts['conflict_state'] = 'stop_requested'
  return [], 'close', opts
 if intent == 'repair' or mixed_feelings(text):
  _state.pop(scope, None)
  opts['serious'] = True
  return [], 'ack', opts
 # Unclear targeting, quoted speech, questions about insults: never infer conflict.
 ambiguous=any(x in t for x in ['“','”','「','」','"','他说','她说','别人','队友','什么意思','怎么回','怎么骂','翻译','举例','假如','如果','不是骂你','没骂你','别骂','不要骂','骂人'])
 if intent=='apology' or any(x in t for x in ['不骂了','别说了','停下','换个话题','正常聊','算了']):
  _state.pop(scope,None)
  return ['DFY-017'] if intent=='apology' else ['DFY-014'],'ack',opts
 if intent=='comfort':
  _state.pop(scope,None);opts['serious']=True
  return ['DFY-013'],'comfort',opts
 direct=not ambiguous and intent=='insult' and t.startswith('你') and cue in ('废物','傻逼','傻逼玩意','蠢货','狗东西')
 continued=not ambiguous and old and bool(re.fullmatch(r'(?:急了[？?]?|这就破防了[？?]?|就骂你[，,]?你能怎样[？?]?|你能怎样[？?]?)',t))
 if direct or continued:
  _state[scope]=now;opts.update(scene='conflict',conflict_state='active',max_intensity=3,context_tags=['ongoing_direct_abuse' if old else 'direct_abuse_to_bot'])
  return ['DFY-036' if old else 'DFY-031'],'complain',opts
 # Do not carry anger into unrelated or normal turns.
 _state.pop(scope,None)
 if re.search('晚安|睡了|睡觉去了',t):return ['DFY-002'],'close',opts
 if re.search('我去洗澡|我先忙|我要忙|先去忙',t):return ['DFY-001'],'ack',opts
 if re.search('不想说|先不说',t):return ['DFY-014'],'ack',opts
 if intent=='praise' or re.search('解释.{0,4}(清楚|明白)',t):return ['DFY-003','DFY-004'],'accept_praise',opts
 if re.search('给你留.{0,5}(蛋糕|好吃|吃的)',t):return ['DFY-005'],'coquetry',opts
 if re.search('想不想.{0,4}(玩|一起)|要不要.{0,4}一起玩',t):return ['DFY-006'],'invite',opts
 if intent=='celebrate' and re.search('终于.{0,8}(交完|提交|交上去|做完|完成|通过)',t):return ['DFY-009'],'ack',opts
 if re.search('我说的是|你听反了',t):opts['context_tags']=['confirmed_misunderstanding'];return ['DFY-015'],'apologize',opts
 if re.search('你记错|你记反|记岔了',t):opts['context_tags']=['confirmed_correction'];return ['DFY-016'],'apologize',opts
 if re.search('别剧透|不要剧透|后面的别告诉',t):opts['context_tags']=['explicit_spoiler_limit'];return ['DFY-024'],'ack',opts
 return [],'ack',opts

def prompt(text,*,scope,is_owner,is_group,tier='',sender_id=''):
 cfg=json.loads((ROOT/'service.json').read_text(encoding='utf-8'))
 if not cfg.get('enabled') or (is_group and not cfg.get('groups_enabled',False)) or (cfg.get('owner_only',True) and not is_owner):return ''
 if is_group and not sender_id:return ''
 # Owner is close in private; regular/close friends get familiar, including in groups.
 rel='close' if is_owner and not is_group else 'familiar' if tier in {'regular','close','friend','familiar'} else 'any'
 state_scope=json.dumps([scope,str(sender_id or '')],ensure_ascii=True)
 ids,act,opts=route(text,scope=state_scope,relationship=rel)
 # Group text may address another participant; never infer a conflict target here.
 if is_group and opts.get('scene')=='conflict':
  _state.pop(state_scope,None)
  return ''
 m=load();cards=m.select(ids,act=act,**opts)
 rendered=m.render(cards)
 return '\n<style_cards_v5>\n'+rendered+'\n当前场景由有限规则识别，仍须核对完整上下文；不贴合就不用。不要提卡片或解释这些规则。\n</style_cards_v5>\n' if rendered else ''
