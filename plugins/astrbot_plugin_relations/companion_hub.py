"""Authenticated local companion controls. Never listen on a network interface."""
import asyncio
import base64
from datetime import datetime
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time
from uuid import UUID

ACCOUNT = re.compile(r"xiaochuang_[0-9a-f]{32}")


class CompanionHub:
    def __init__(self, plugin, path, directory):
        self.plugin = plugin
        self.path = Path(path)
        self.directory = Path(directory)
        self.socket_path = self.directory / "companion.sock"
        self.server = None
        self.active_socket = None
        self.pin = None
        self.fixed = dict(plugin.cfg.get("verified_webchat_profiles") or {})
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS companion_pairs (
                    account TEXT PRIMARY KEY, person TEXT NOT NULL UNIQUE, paired REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS companion_cutoffs (
                    account TEXT PRIMARY KEY, changed REAL NOT NULL);
            """)
            self.dynamic = dict(db.execute("SELECT account, person FROM companion_pairs WHERE person=?",
                                           (plugin.owner_qq,)))
            self.cutoffs = dict(db.execute("SELECT account, changed FROM companion_cutoffs"))
        self.reload()

    def connect(self):
        return sqlite3.connect(self.path, timeout=2)

    def reload(self):
        self.plugin.cfg["verified_webchat_profiles"] = {**self.dynamic, **self.fixed}

    def issue(self):
        # A restart invalidates unused codes. Only the verified owner QQ handler invokes this.
        code = base64.b32encode(secrets.token_bytes(10)).decode("ascii")
        self.pin = [hashlib.sha256(code.encode()).digest(), time.monotonic() + 300, 0]
        return "-".join(code[i:i+4] for i in range(0,16,4))

    def _cut(self, db, account):
        now = time.time()
        db.execute("INSERT OR REPLACE INTO companion_cutoffs VALUES(?,?)", (account, now))
        self.cutoffs[account] = now
        # Clear the old identity's short-term hints on both sides of a binding change.
        prefix = "webchat:FriendMessage:webchat!" + account + "!"
        if self.plugin.short_state:
            db.execute("DELETE FROM short_state WHERE substr(conversation_id,1,?)=?", (len(prefix),prefix))

    def redeem(self, account, code):
        if (not self.pin or self.pin[1] < time.monotonic() or self.pin[2] >= 5
                or not ACCOUNT.fullmatch(account) or not isinstance(code, str)):
            return False
        code = re.sub(r"[\s-]", "", code).upper()
        if not secrets.compare_digest(self.pin[0], hashlib.sha256(code.encode()).digest()):
            self.pin[2] += 1
            return False
        person = self.plugin.owner_qq
        if account in self.fixed or self.dynamic or person in self.fixed.values():
            return False
        self.pin = None
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO companion_pairs VALUES(?,?,?)", (account, person, time.time()))
            self._cut(db, account)
        self.dynamic[account] = person
        self.reload()
        return True

    def unlink(self, account=None):
        if account is None:
            self.pin = None
            account = next(iter(self.dynamic), None)
        if not account or account not in self.dynamic:
            return False
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM companion_pairs WHERE account=?", (account,))
            self._cut(db, account)
        self.pin = None
        del self.dynamic[account]
        self.reload()
        return True

    def command(self, sub, sender, umo):
        if sender != self.plugin.owner_qq or umo != self.plugin._owner_umo() or "FriendMessage" not in umo or "webchat:" in umo:
            return "请用主人的 QQ 私聊进行配对。"
        if sub == "解除配对":
            return "已解除小窗配对，原有聊天记录保留。" if self.unlink() else "没有可解除的动态配对，待用配对码已失效。"
        if self.dynamic or self.plugin.owner_qq in self.fixed.values():
            return "已配对。更换浏览器前请先在这里发 /关系 解除配对。"
        return ("小窗配对码 " + self.issue() + "\n5 分钟内有效，只能使用一次。仅在你自己的小窗「记忆与关系」里输入。"
                "配对后该浏览器能查看和修改你的私聊记忆，请勿转发。")

    def _scope(self, req):
        account = req["account"]
        if not ACCOUNT.fullmatch(account):
            raise ValueError
        scope = "webchat:FriendMessage:webchat!" + account + "!" + str(UUID(req["scope"]))
        actor = self.plugin.cfg["verified_webchat_profiles"].get(account, account)
        peers = self.plugin._paired_scopes(actor, scope, True)
        return account, actor, scope, peers

    def dispatch(self, req):
        account, actor, scope, peers = self._scope(req)
        data = req["data"]
        op = data.get("op")
        if op == "pair":
            ok = self.redeem(account, data.get("code"))
            return {"ok": ok, "error": "" if ok else "invalid_pair"}
        if op == "unlink":
            ok = self.unlink(account)
            return {"ok": ok, "error": "" if ok else "not_paired"}
        plug = self.plugin
        if op == "intent":
            try:
                from .expression_intent import window_expression
            except ImportError:
                from expression_intent import window_expression
            return {"ok": True, "intent": window_expression(data["text"])["intent"]}
        opts = dict(viewer=actor, peers=peers)
        # Only BotService can supply received, after committing its own
        # messages table. The public memory endpoint rejects both fields.
        if op in ("delivered","list") and data.get("received"):
            row = data["received"]
            ts = datetime.fromisoformat(row["time"]).timestamp()
            start = datetime.fromisoformat(row["started"]).timestamp()
            if (type(row["id"]) is int and row["id"] > 0 and isinstance(row["text"],str)
                    and 0 < len(row["text"]) <= 1600 and min(ts,start) > self.cutoffs.get(account,0)):
                plug.companion.observe(actor,scope,"private:"+str(row["id"]),row["text"],
                                       viewer=actor,speaker="companion",delivered=True,occurred_at=ts,prompt=row["prompt"])
        if op == "delivered":
            return {"ok":True}
        if op == "list":
            if "plans" in data and type(data["plans"]) is not bool:
                return {"ok":False,"error":"invalid"}
            before = data.get("before")
            if before is not None and (type(before) is not int or before < 1):
                return {"ok": False, "error": "invalid"}
            rows = plug.store.list_private_memories(actor, scope, peers=peers, before_id=before,
                                                     plans_only=bool(data.get("plans")), limit=20)
            return dict(ok=True, paired=actor!=account, removable=account in self.dynamic,
                        memories=rows, paused=plug.contact_preferences.paused(actor),
                        state=plug.companion.status(actor,scope,**opts))
        if op == "contact" and type(data.get("paused")) is bool:
            plug.contact_preferences.observe(actor, "别再联系我" if data["paused"] else "可以主动联系我")
            if data["paused"]:
                plug._agency_pending.pop(actor, None)
                plug._cancel_agency_task(actor)
            return {"ok": True}
        if op == "topic":
            if type(data.get("muted")) is not bool or not isinstance(data.get("ref"),str):
                return {"ok":False,"error":"invalid"}
            ok = plug.companion.set_topic(actor,scope,data["ref"],data["muted"],**opts)
            return {"ok":ok,"error":"" if ok else "conflict"}
        if op == "drop_cue":
            ref = data.get("ref")
            if not isinstance(ref,str) or not ref or len(ref)>128:
                return {"ok":False,"error":"invalid"}
            ok = bool(plug.companion.forget(actor,scope,ref,**opts))
            if ok:
                # Exclude old raw replies as well as the derived interest.
                with closing(self.connect()) as db,db:
                    self._cut(db,account)
                if plug.short_state:
                    for channel in (scope,*peers):
                        if not channel.endswith("!"):
                            plug.short_state.save(channel,{})
            return {"ok":ok,"error":"" if ok else "not_found"}
        if op not in ("edit","forget","retract","complete","cancel"):
            return {"ok":False,"error":"invalid"}
        if not all(type(data.get(k)) is int and 0 < data[k] < 2**62 for k in ("id","revision")):
            return {"ok":False,"error":"invalid"}
        result = plug.store.update_private_memory(
            actor,scope,data["id"],op,data["revision"],peers=peers,
            summary=data.get("summary"),event_time=data.get("event_time"))
        if result.get("ok"):
            if op in ("forget","retract","edit"):
                with closing(self.connect()) as db,db:
                    self._cut(db,account)
            for source in result.pop("forgotten_event_ids",[]):
                plug.companion.forget_source(actor,scope,str(source),**opts)
            if plug.short_state and op in ("forget","retract","edit"):
                for channel in (scope,*peers):
                    if not channel.endswith("!"):
                        plug.short_state.save(channel,{})
        return result

    async def _client(self, reader, writer):
        result = {"ok":False,"error":"unavailable"}
        try:
            raw = await asyncio.wait_for(reader.readline(), 3)
            req = json.loads(raw)
            result = self.dispatch(req)
        except (KeyError,TypeError,ValueError,AttributeError):
            result = {"ok":False,"error":"invalid"}
        except Exception as exc:
            self.plugin_logger.warning("[relations] control request failed: %s",type(exc).__name__)
        try:
            writer.write(json.dumps(result,ensure_ascii=False).encode("utf-8")+b"\n")
            await asyncio.wait_for(writer.drain(),3)
        finally:
            writer.close()
            await writer.wait_closed()

    async def start(self, logger):
        self.plugin_logger = logger
        if os.name=="nt" or not self.directory.is_dir():
            return
        st = self.directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_mode & 0o077:
            raise PermissionError("private directory required")
        if self.socket_path.exists():
            if not self.socket_path.is_socket():
                raise PermissionError("unexpected file")
            self.socket_path.unlink()
        self.server = await asyncio.start_unix_server(self._client, str(self.socket_path), limit=16384,
                                                      start_serving=False)
        os.chmod(self.socket_path,0o600)
        if os.geteuid() != st.st_uid:
            os.chown(self.socket_path,st.st_uid,st.st_gid)
        self.active_socket = self.socket_path.stat().st_ino
        await self.server.start_serving()

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            if self.socket_path.is_socket() and self.socket_path.stat().st_ino==self.active_socket:
                self.socket_path.unlink()
