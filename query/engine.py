import os
import asyncio

from query.embedding import TextEmbedding
import tiktoken


from graphrag.query.llm.oai.chat_openai import ChatOpenAI
from graphrag.query.llm.oai.typing import OpenaiApiType
from graphrag.query.structured_search.drift_search.drift_context import (
    DRIFTSearchContextBuilder,
)
from graphrag.query.structured_search.local_search.mixed_context import (
    LocalSearchMixedContext,
)
from graphrag.query.structured_search.local_search.search import LocalSearch
from graphrag.query.structured_search.drift_search.search import DRIFTSearch
from graphrag.config.models.drift_search_config import DRIFTSearchConfig

from indexer.models import Project
from query.adapter import GraphRAGAdapter
from query.vector_store import VectorStore

from typing import Any


class QueryEngine:
    def __init__(self, project_id: int):
        self.adapter = GraphRAGAdapter()

        llm_model = "gpt-4o"
        api_key = os.environ.get("OPENAI_API_KEY")
        self.llm = ChatOpenAI(
            api_key=api_key,
            model=llm_model,
            api_type=OpenaiApiType.OpenAI,
            max_retries=20,
        )
        encoding_model = llm_model
        self.token_encoder = tiktoken.encoding_for_model(encoding_model)

        self.project = Project.objects.get(id=project_id)
        self.communities, self.reports = (
            self.adapter.generate_rag_communities_and_reports(self.project)
        )
        self.entities = self.adapter.generate_rag_entities(self.project)
        self.relationships = self.adapter.generate_rag_relationships(self.project)
        self.text_units = self.adapter.generate_text_units(self.project)
        self.description_embedding_store = VectorStore(project_id=project_id)

        text_embedder = TextEmbedding(max_retries=20)

        self.local_context_builder = LocalSearchMixedContext(
            text_embedder=text_embedder,
            entities=self.entities,
            entity_text_embeddings=self.description_embedding_store,
            relationships=self.relationships,
            text_units=self.text_units,
        )

        drift_params = DRIFTSearchConfig(
            temperature=0,
            max_tokens=12_000,
            primer_folds=1,
            drift_k_followups=3,
            n_depth=3,
            n=1,
        )
        self.drift_context_builder = DRIFTSearchContextBuilder(
            chat_llm=self.llm,
            text_embedder=text_embedder,
            entities=self.entities,
            relationships=self.relationships,
            reports=self.reports,
            entity_text_embeddings=self.description_embedding_store,
            text_units=self.text_units,
            config=drift_params,
        )

        self.local_search = LocalSearch(
            llm=self.llm, context_builder=self.local_context_builder
        )
        self.drift_search = DRIFTSearch(
            llm=self.llm, context_builder=self.drift_context_builder
        )

    async def aquery(
        self, query: str, method="simple", conversation_history: Any = None
    ) -> str:
        if method == "simple":
            data = await self.local_search.asearch(query, conversation_history)
        else:
            data = await self.drift_search.asearch(query, conversation_history)
        return data.response

    def query(self, query: str):
        search_results = asyncio.run(self.aquery(query))

        return search_results
