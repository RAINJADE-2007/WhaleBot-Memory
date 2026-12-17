"""Append a delivered assistant message without inventing a user turn.

The caller is responsible for delivery.  This module neither sends messages nor
logs message contents, and deliberately has no unsafe whole-history fallback.
"""


async def conversation_predates(manager, scope, cid, sent_at) -> bool:
    """Check only creation metadata before adopting an old delivered message."""
    try:
        from datetime import datetime, timezone
        from sqlalchemy import select
        from astrbot.core.db.po import ConversationV2
        if not cid or not scope or float(sent_at) <= 0:
            return False
        async with manager.db.get_db() as session:
            row = (await session.execute(select(ConversationV2.created_at).where(
                ConversationV2.conversation_id == cid,
                ConversationV2.user_id == scope,
            ))).one_or_none()
        if not row or not row[0]:
            return False
        created = row[0]
        if isinstance(created, str):
            created = datetime.fromisoformat(created.replace('Z','+00:00'))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return created.timestamp() <= float(sent_at)
    except Exception:
        return False


async def append_assistant(manager, scope: str, text: str,
                           expected_cid: str | None = None,delivery_id: str = '') -> str | None:
    """Return the conversation id on persistence/idempotent success, else None.

    An existing conversation is changed only if its complete original content
    still matches.  A racing append is re-read up to three times; a changed
    current conversation is never followed into a different conversation.
    """
    if not isinstance(scope, str) or not scope or not isinstance(text, str) or not text.strip():
        return None

    try:
        db = getattr(manager, "db", None)
        get_db = getattr(db, "get_db", None)
        if not callable(get_db):
            return None

        # Optional framework dependencies stay inside the adapter boundary.
        import json
        from sqlalchemy import select, update, text as sql_text
        from astrbot.core.db.po import ConversationV2

        message = {
            "role": "assistant",
            "content": [{"type": "text", "text": text}],
        }

        def history_list(content):
            value = json.loads(content) if isinstance(content, str) else content
            if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
                return None
            return value

        def already_last(history):
            if not history or history[-1].get("role") != "assistant":
                return False
            content = history[-1].get("content")
            if isinstance(content, str):
                return content == text
            if not isinstance(content, list) or not content:
                return False
            if not all(isinstance(part, dict) and part.get("type") == "text"
                       and isinstance(part.get("text"), str) for part in content):
                return False
            return "".join(part["text"] for part in content) == text

        cid = await manager.get_curr_conversation_id(scope)
        if expected_cid is not None and cid != expected_cid:
            return None
        if not cid:
            # First-contact proactive delivery may precede any incoming message.
            # The framework creates and selects this conversation atomically as
            # far as its public API allows; verify the selected id afterwards.
            created = await manager.new_conversation(scope, content=[] if delivery_id else [message])
            cid = await manager.get_curr_conversation_id(scope)
            if not isinstance(cid, str) or not cid or (isinstance(created, str) and created != cid):
                return None
        if not isinstance(cid, str):
            return None

        for _ in range(3):
            if await manager.get_curr_conversation_id(scope) != cid:
                return None
            async with get_db() as session:
                if delivery_id:
                    await session.execute(sql_text('CREATE TABLE IF NOT EXISTS relations_history_receipts('
                        'scope TEXT NOT NULL,cid TEXT NOT NULL,delivery_id TEXT NOT NULL,PRIMARY KEY(scope,cid,delivery_id))'))
                    exists=(await session.execute(sql_text('SELECT 1 FROM relations_history_receipts WHERE scope=:scope AND cid=:cid AND delivery_id=:id'),
                        {'scope':scope,'cid':cid,'id':delivery_id})).first()
                    if exists:return cid
                row = (await session.execute(
                    select(ConversationV2.content).where(
                        ConversationV2.conversation_id == cid,
                        ConversationV2.user_id == scope,
                    )
                )).one_or_none()
                if row is None:
                    return None
                original = row[0]
                history = history_list(original)
                if history is None:
                    return None
                if await manager.get_curr_conversation_id(scope) != cid:
                    return None
                if not delivery_id and already_last(history):
                    return cid

                result = await session.execute(
                    update(ConversationV2).where(
                        ConversationV2.conversation_id == cid,
                        ConversationV2.user_id == scope,
                        ConversationV2.content == original,
                    ).values(content=[*history, message])
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount == 1:
                    if delivery_id:
                        await session.execute(sql_text('INSERT OR IGNORE INTO relations_history_receipts VALUES(:scope,:cid,:id)'),
                                              {'scope':scope,'cid':cid,'id':delivery_id})
                    await session.commit()
                    return cid if await manager.get_curr_conversation_id(scope) == cid else None
                await session.rollback()
        return None
    except Exception:
        # A caller can retain a temporary scoped anchor when history persistence
        # is unavailable; arbitrary database/transport exception text is private.
        return None
