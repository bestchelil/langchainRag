import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.app.services.wiki_source_drafts import generate_source_drafts
from backend.db.knowledge_models import KnowledgeBase, KnowledgeChunk, KnowledgeSource


def test_draft_uses_scoped_real_chunks_without_publication():
    engine = create_engine("sqlite://")
    for table in (KnowledgeBase.__table__, KnowledgeSource.__table__, KnowledgeChunk.__table__):
        table.create(engine)
    with Session(engine) as session:
        session.add_all([KnowledgeBase(id="kb1", name="one", created_by="admin"),
                         KnowledgeBase(id="kb2", name="two", created_by="admin")])
        session.flush()
        session.add(KnowledgeSource(id="s1", knowledge_base_id="kb1", filename="a.pdf",
                                    source_sha256="a" * 64, artifact_path="b" * 32))
        session.flush()
        session.add(KnowledgeChunk(id="c1", source_id="s1", sequence=0, content="GPIO info",
                                   start_offset=0, end_offset=9, locators=[]))
        session.flush()
        calls = []

        async def model(prompt):
            calls.append(prompt)
            if len(calls) == 1:
                return '[{"title":"GPIO","page_type":"concept","chunk_ids":["c1"]}]'
            return "# GPIO\nDraft from evidence"

        drafts = asyncio.run(generate_source_drafts(
            session, knowledge_base_id="kb1", source_id="s1", generate=model,
        ))
        assert drafts[0].topic.evidence[0].chunk_id == "c1"
        assert len(calls) == 2
        with pytest.raises(LookupError):
            asyncio.run(generate_source_drafts(
                session, knowledge_base_id="kb2", source_id="s1", generate=model,
            ))
        assert len(calls) == 2
    engine.dispose()
