import asyncio
import os
import tiktoken


from graphrag.query.llm.oai.chat_openai import ChatOpenAI
from graphrag.query.llm.oai.embedding import OpenAIEmbedding
from graphrag.query.llm.oai.typing import OpenaiApiType
from graphrag.query.structured_search.drift_search.drift_context import (
    DRIFTSearchContextBuilder,
)
from graphrag.query.structured_search.drift_search.search import DRIFTSearch
from graphrag.config.models.drift_search_config import DRIFTSearchConfig


from indexer.models import Project
from query.adapter import GraphRAGAdapter
from query.vector_store import VectorStore

class QueryEngine:
    def __init__(self, project_id: int):
        self.adapter = GraphRAGAdapter()

        llm_model = 'gpt-4-turbo-preview'
        api_key = os.environ.get("OPENAI_API_KEY")
        self.llm = ChatOpenAI(
            api_key=api_key,
            model=llm_model,
            api_type=OpenaiApiType.OpenAI,
            max_retries=20,
        )

        self.token_encoder = tiktoken.encoding_for_model(llm_model)
        self.embedding_model = 'text-embedding-3-large'
        self.project = Project.objects.get(id=project_id)
        project = Project.objects.get()
        self.communities, self.reports = self.adapter.generate_rag_communities_and_reports(project)
        self.entities = self.adapter.generate_rag_entities(project)
        self.relationships = self.adapter.generate_rag_relationships(project)
        self.text_units = self.adapter.generate_text_units(project)
        self.description_embedding_store = VectorStore(project_id=project_id)

        text_embedder = OpenAIEmbedding(
            api_key=api_key,
            api_base=None,
            api_type=OpenaiApiType.OpenAI,
            model=self.embedding_model,
            deployment_name=self.embedding_model,
            max_retries=20,
        )

        drift_params = DRIFTSearchConfig(
            temperature=0,
            max_tokens=12_000,
            primer_folds=1,
            drift_k_followups=3,
            n_depth=3,
            n=1,
        )

        self.context_builder = DRIFTSearchContextBuilder(
            chat_llm=self.llm,
            text_embedder=text_embedder,
            entities=self.entities,
            relationships=self.relationships,
            reports=self.reports,
            entity_text_embeddings=self.description_embedding_store,
            text_units=self.text_units,
            token_encoder=self.token_encoder,
            config=drift_params,
        )

        self.search = DRIFTSearch(
            llm=self.llm, context_builder=self.context_builder, token_encoder=self.token_encoder
        )

    async def aquery(self, query: str):
        search_results = await self.search.asearch(query)
        return search_results

    def query(self, query: str):
        loop = asyncio.get_event_loop()
        search_results = loop.run_until_complete(self.aquery(query))
        loop.close()

        return search_results
    