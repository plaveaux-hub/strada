"""Partial structure (F-07): the log of matrix links moved from one node to another."""
from core.timeutil import utcnow

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from packages.core.models.base import Base


class EdgeMove(Base):
    """One end of a matrix link (BT–CC, CC–BP, BP–DC) re-pointed to another node, with the reason.
    The scores travel with the link; the link is marked stale until the analyst confirms them."""
    __tablename__ = "edge_moves"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=False, index=True)
    edge_id = Column(Integer, nullable=True, index=True)      # the edge after the move (NULL if merged away)
    matrix_type = Column(String(10), nullable=False)
    end = Column(String(10), nullable=False)                   # source | target
    mode = Column(String(10), nullable=False, default="move")  # move | copy | merge
    from_type = Column(String(30), nullable=False)
    from_id = Column(String(50), nullable=False)
    to_type = Column(String(30), nullable=False)
    to_id = Column(String(50), nullable=False)
    other_type = Column(String(30), nullable=False)            # the end that did not move
    other_id = Column(String(50), nullable=False)
    why = Column(Text, nullable=False)
    moved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    moved_at = Column(DateTime, default=utcnow, nullable=False)
