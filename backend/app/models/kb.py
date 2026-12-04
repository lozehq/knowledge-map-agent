from sqlalchemy import Column, Integer, String, Text, ForeignKey, DateTime, JSON, Boolean
from sqlalchemy.sql import func
from ..database import Base

class KnowledgeBase(Base):
    __tablename__ = 'knowledge_bases'
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, default='')
    doc_count = Column(Integer, default=0)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())

class KBChunk(Base):
    __tablename__ = 'kb_chunks'
    id = Column(Integer, primary_key=True, autoincrement=True)
    kb_id = Column(Integer, ForeignKey('knowledge_bases.id', ondelete='CASCADE'), nullable=False, index=True)
    content = Column(Text, nullable=False)
    embedding = Column(JSON, nullable=False)  # We store vector as a JSON array of floats
    source_file = Column(String(255), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    created_at = Column(DateTime, server_default=func.now())
