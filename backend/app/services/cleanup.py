"""Deletes the public demo's data after a while, and expired admin sessions."""

import logging
from datetime import timedelta

from sqlalchemy import delete, select

from app.config import get_settings
from app.db.models import AdminSession, Conversation, utcnow
from app.db.session import Database

logger = logging.getLogger(__name__)


def run(database: Database) -> int:
    """Returns how many web conversations it deleted."""
    limit = utcnow() - timedelta(hours=get_settings().web_session_ttl_hours)
    with database.write() as session:
        old = session.scalars(
            select(Conversation).where(Conversation.channel == "web", Conversation.last_activity_at < limit)
        ).all()
        for conversation in old:
            # Messages, appointments (and their slots), contacts and pending actions go with it (ON DELETE CASCADE).
            session.delete(conversation)
        session.execute(delete(AdminSession).where(AdminSession.expires_at < utcnow()))
    if old:
        logger.info("Cleanup: %d inactive web conversations deleted", len(old))
    return len(old)
