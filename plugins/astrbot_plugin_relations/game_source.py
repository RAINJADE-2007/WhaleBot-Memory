"""Game identity and conservative quota accounting; no network or state IO."""
import math
import re
from urllib.parse import urlsplit,unquote

PATHS={'原神':'ys','崩坏星穹铁道':'sr','重返未来1999':'reverse1999'}
DOMAINS={'原神':('ys.mihoyo.com','genshin.hoyoverse.com'),
 '崩坏星穹铁道':('sr.mihoyo.com','honkai-star-rail.hoyoverse.com'),
 '重返未来1999':('re.bluepoch.com',)}
DENY=re.compile(r'下载|安装|安卓版|苹果版|破解版|电脑版|渠道服|充值|礼包码|兑换码|抽卡建议|强度榜|配队推荐|客户端|download|\.apk',re.I)

def story_source_allowed(topic,url,title='',trusted_only=False):
 try:p=urlsplit(url);host=(p.hostname or '').lower()
 except ValueError:return False
 if p.scheme not in ('https','http') or p.username or p.password:return False
 if DENY.search(title+' '+unquote(url)):return False
 if host=='wiki.biligame.com':
  return topic in PATHS and p.path.startswith('/'+PATHS[topic]+'/') and not re.search(r'(?:分类|模板|文件|特殊|用户|讨论|Category|Template|File|Special|User|Talk)[:：]',unquote(p.path),re.I)
 if trusted_only:return host in DOMAINS.get(topic,())
 # Foreign official sites cannot supply facts for this game.
 if any(host in values for values in DOMAINS.values()):return host in DOMAINS.get(topic,())
 return True

class CreditBudget:
 """An unchanged/delayed usage snapshot must never refill local reservations."""
 def __init__(self,remaining=None):self.remaining=remaining
 def reconcile(self,usage):
  limits=[]
  for section,used,limit in [('key','usage','limit'),('account','plan_usage','plan_limit')]:
   row=usage.get(section) or {};cap=row.get(limit);spent=row.get(used)
   if isinstance(cap,(int,float)) and isinstance(spent,(int,float)) and math.isfinite(cap) and math.isfinite(spent):limits.append(max(0,cap-spent))
  if not limits:raise ValueError('usage_limit_unavailable')
  server=min(limits);self.remaining=server if self.remaining is None else min(self.remaining,server)
  return self.remaining
 def reserve(self,credits=1):
  if self.remaining is None or self.remaining<credits:raise ValueError('quota_exhausted')
  self.remaining-=credits
  return self.remaining
