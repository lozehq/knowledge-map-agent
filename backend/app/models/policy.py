from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, text as sa_text
from sqlalchemy.sql import func

from ..database import Base


class PolicyDocument(Base):
    __tablename__ = 'policy_documents'

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_id = Column(String(80), nullable=False, unique=True, index=True)
    title = Column(String(500), nullable=False)
    # Item 4 audit (P2-3): server_default 让绕过 ORM 的 INSERT (脚本 / alembic data migration / sqlite3 CLI) 也能落地默认值
    source_url = Column(String(2048), nullable=False, server_default=sa_text("''"))
    source_type = Column(String(40), nullable=False, server_default=sa_text("'unknown'"))
    source_host = Column(String(255), nullable=False, server_default=sa_text("''"))
    region = Column(String(120), nullable=False, server_default=sa_text("''"))
    department = Column(String(200), nullable=False, server_default=sa_text("''"))
    publish_date = Column(String(80), nullable=False, server_default=sa_text("''"))
    effective_date = Column(String(80), nullable=False, server_default=sa_text("''"))
    expiry_date = Column(String(80), nullable=False, server_default=sa_text("''"))
    classification_status = Column(String(40), nullable=False, server_default=sa_text("'unknown'"))
    extraction_status = Column(String(40), nullable=False, server_default=sa_text("'partial'"))
    needs_review = Column(Boolean, nullable=False, server_default=sa_text('1'))
    confidence = Column(Float, nullable=False, server_default=sa_text('0.0'))
    summary_json = Column(JSON, nullable=False, server_default=sa_text("'{}'"))
    fetch_meta_json = Column(JSON, nullable=False, server_default=sa_text("'{}'"))
    tags_json = Column(JSON, nullable=False, server_default=sa_text("'[]'"))
    content_text = Column(Text, nullable=False, server_default=sa_text("''"))
    markdown = Column(Text, nullable=False, server_default=sa_text("''"))
    markdown_path = Column(String(1000), nullable=False, server_default=sa_text("''"))
    raw_path = Column(String(1000), nullable=False, server_default=sa_text("''"))
    content_hash = Column(String(64), nullable=False, server_default=sa_text("''"))
    url_hash = Column(String(64), nullable=True, unique=True)
    created_by_user_id = Column(Integer, ForeignKey('users.id'), nullable=True, index=True)
    status = Column(String(24), nullable=False, server_default=sa_text("'active'"), index=True)
    legacy_record_json = Column(JSON, nullable=False, server_default=sa_text("'{}'"))
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


Index('ix_policy_documents_region', PolicyDocument.region)
Index('ix_policy_documents_department', PolicyDocument.department)
Index('ix_policy_documents_source_host', PolicyDocument.source_host)
Index('ix_policy_documents_publish_date', PolicyDocument.publish_date)
Index('ix_policy_documents_content_hash', PolicyDocument.content_hash)
Index('ix_policy_documents_created_at', PolicyDocument.created_at)


class PolicyEntity(Base):
    __tablename__ = 'policy_entities'

    id = Column(Integer, primary_key=True, autoincrement=True)
    entity_key = Column(String(220), nullable=False, unique=True, index=True)
    entity_type = Column(String(80), nullable=False, index=True)
    name = Column(String(500), nullable=False)
    normalized_name = Column(String(500), nullable=False, server_default=sa_text("''"), index=True)
    metadata_json = Column(JSON, nullable=False, server_default=sa_text("'{}'"))
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class PolicyEvidence(Base):
    __tablename__ = 'policy_evidence'

    id = Column(Integer, primary_key=True, autoincrement=True)
    document_pk = Column(Integer, ForeignKey('policy_documents.id', ondelete='CASCADE'), nullable=False, index=True)
    evidence_key = Column(String(220), nullable=False, unique=True, index=True)
    evidence_type = Column(String(80), nullable=False, server_default=sa_text("'source'"), index=True)
    text = Column(Text, nullable=False, server_default=sa_text("''"))
    snippet = Column(Text, nullable=False, server_default=sa_text("''"))
    confidence = Column(Float, nullable=False, server_default=sa_text('0.0'))
    metadata_json = Column(JSON, nullable=False, server_default=sa_text("'{}'"))
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


Index('ix_policy_evidence_doc_type', PolicyEvidence.document_pk, PolicyEvidence.evidence_type)


class PolicyRelation(Base):
    __tablename__ = 'policy_relations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_entity_id = Column(Integer, ForeignKey('policy_entities.id', ondelete='CASCADE'), nullable=False, index=True)
    target_entity_id = Column(Integer, ForeignKey('policy_entities.id', ondelete='CASCADE'), nullable=False, index=True)
    document_pk = Column(Integer, ForeignKey('policy_documents.id', ondelete='CASCADE'), nullable=False, index=True)
    evidence_pk = Column(Integer, ForeignKey('policy_evidence.id', ondelete='SET NULL'), nullable=True, index=True)
    relation_type = Column(String(80), nullable=False, index=True)
    weight = Column(Float, nullable=False, server_default=sa_text('1.0'))
    metadata_json = Column(JSON, nullable=False, server_default=sa_text("'{}'"))
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint('source_entity_id', 'target_entity_id', 'relation_type', 'document_pk', name='uq_policy_relation_doc_pair'),
    )

