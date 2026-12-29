from dataclasses import dataclass
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Request
from sqlalchemy import or_, true

from app.db.models import Conversation
from app.db.session import Database
from app.services import auth, conversations, demo_data

VISITOR_COOKIE = "session"
ADMIN_COOKIE = "admin_session"


def database(request: Request) -> Database:
    return request.app.state.database


@dataclass(frozen=True)
class Viewer:
    """
    Who is looking at the panel. The admin sees everything. A visitor sees the fictional data and their own
    web conversation, and can only act on their own.
    """

    is_admin: bool
    own_conversation_id: int | None

    def visible(self):
        """Filter for the conversations this viewer may see."""
        if self.is_admin:
            return true()
        return or_(Conversation.channel == demo_data.CHANNEL, Conversation.id == self.own_conversation_id)

    def can_see(self, conversation: Conversation) -> bool:
        return self.is_admin or conversation.channel == demo_data.CHANNEL or conversation.id == self.own_conversation_id

    def can_act_on(self, conversation: Conversation) -> bool:
        """The fictional conversations are read-only for everyone, so visitors cannot vandalize them."""
        if conversation.channel == demo_data.CHANNEL:
            return False
        return self.is_admin or conversation.id == self.own_conversation_id


def get_viewer(
    db: Annotated[Database, Depends(database)],
    visitor: Annotated[str | None, Cookie(alias=VISITOR_COOKIE)] = None,
    admin: Annotated[str | None, Cookie(alias=ADMIN_COOKIE)] = None,
) -> Viewer:
    is_admin = auth.is_admin(db, admin)
    with db.read() as session:
        own = conversations.find_by_key(session, "web", visitor)
    return Viewer(is_admin, own.id if own else None)


def get_visible_conversation(conversation_id: int, viewer: "ViewerDep", db: Annotated[Database, Depends(database)]):
    with db.read() as session:
        conversation = session.get(Conversation, conversation_id)
    # Another visitor's conversation answers exactly like one that does not exist.
    if conversation is None or not viewer.can_see(conversation):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conversation


ViewerDep = Annotated[Viewer, Depends(get_viewer)]
DatabaseDep = Annotated[Database, Depends(database)]
