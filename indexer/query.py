import asyncio
import os
import tiktoken

from typing import Any
from graphrag.model.community import Community as GraphRAGCommunity
from graphrag.model.community_report import CommunityReport as GraphRAGCommunityReport
from graphrag.model.entity import Entity as GraphRAGEntity
from graphrag.model.relationship import Relationship as GraphRAGRelationship
from graphrag.model.text_unit import TextUnit as GraphRAGTextUnit
from graphrag.model.types import TextEmbedder
from graphrag.vector_stores.base import (
    BaseVectorStore,
    VectorStoreDocument,
    VectorStoreSearchResult,
)

from graphrag.query.llm.oai.chat_openai import ChatOpenAI
from graphrag.query.llm.oai.embedding import OpenAIEmbedding
from graphrag.query.llm.oai.typing import OpenaiApiType
from graphrag.query.structured_search.drift_search.drift_context import (
    DRIFTSearchContextBuilder,
)
from graphrag.query.structured_search.drift_search.search import DRIFTSearch
from graphrag.config.models.drift_search_config import DRIFTSearchConfig

from pgvector.django import CosineDistance # type: ignore

from indexer.models import Project, Reference
from indexer.parser import PythonParser as Parser

# TODO: Move this to a separate folder and cleanup code

class VectorStore(BaseVectorStore):
    def __init__(self, *args, **kwargs):
        project_id = kwargs.pop("project_id")
        self.project = Project.objects.get(id=project_id)
        self.entities = self.project.entities.filter(level=0)
        self.id_filter_list = []
        self.parsers = {}
    
    def _get_parser_for_entity(self, entity_id: int) -> Parser:
        entity = self.project.entities.get(id=entity_id)
        parser = self.parsers.get(entity.full_path, Parser(entity.full_path))
        self.parsers[entity.full_path] = parser

        return parser
    
    def connect(self, **kwargs: Any) -> None:
        """Connect to vector storage."""
        raise NotImplementedError
    
    def load_documents(
        self, _documents: list[Any], _overwrite: bool = True
    ) -> None:
        """Load documents into the vector-store."""
        raise NotImplementedError
    
    def similarity_search_by_vector(
        self, query_embedding: list[float], k: int = 10, **kwargs: Any
    ) -> list[VectorStoreSearchResult]:
        """Perform ANN search by vector."""
        candidate_entities = self.entities.filter(id__in=self.id_filter_list) if self.id_filter_list else self.entities
        top_k_relevant_entities = candidate_entities.annotate(
            distance=CosineDistance('description_embedding', query_embedding)
        ).order_by('distance').limit(k)

        result = []
        for entity in top_k_relevant_entities:
            parser = self._get_parser_for_entity(entity.id)
            text = parser.get_lines(entity.start_line, entity.end_line)
            entity_result = VectorStoreSearchResult(
                document=VectorStoreDocument(
                    id=str(entity.id),
                    text=text,
                    vector=entity.description_embedding,
                    attributes={"type": entity.type},
                ),
                score=1 - abs(entity.distance),
            )
            result.append(entity_result)
        
        return result

    def similarity_search_by_text(
        self, text: str, text_embedder: TextEmbedder, k: int = 10, **kwargs: Any
    ) -> list[VectorStoreSearchResult]:
        """Perform ANN search by text."""
        query_embedding = text_embedder(text)
        if query_embedding:
            return self.similarity_search_by_vector(query_embedding, k)
        return []

    def filter_by_id(self, include_ids: list[str] | list[int]) -> Any:
        """Build a query filter to filter documents by id."""
        self.id_filter_list = [int(id) for id in include_ids]

    def search_by_id(self, id: str) -> VectorStoreDocument:
        """Search for a document by id."""
        entity = self.entities.filter(id=int(id)).first()
        if entity:
            parser = self._get_parser_for_entity(entity.id)
            text = parser.get_lines(entity.start_line, entity.end_line)
            return VectorStoreDocument(id=id, text=text, vector=entity.description_embedding, attributes={"type": entity.type})
    
        return VectorStoreDocument(id=id, text=None, vector=None)

class GraphRAGAdapter:
    def generate_text_units(self, project: Project) -> list[GraphRAGTextUnit]:
        project_entities = project.entities.filter(level=0)
        rag_text_units = []
        parsers = {}
        for entity in project_entities:
            parser = parsers.get(entity.full_path, Parser(entity.full_path))
            parsers[entity.full_path] = parser

            text_unit = GraphRAGTextUnit.from_dict(
                {
                    "id": str(entity.id),
                    "text": parser.get_lines(entity.start_line, entity.end_line),
                },
                short_id_key="id",
            )
            rag_text_units.append(text_unit)

        return rag_text_units
    
    def generate_rag_entities(self, project: Project) -> list[GraphRAGEntity]:
        base_project_entities = project.entities.filter(level=0)
        rag_entities = []
        for entity in base_project_entities:
            parent_entity = entity.parent_entities.first()
            rag_entity = GraphRAGEntity.from_dict(
                {
                    "id": str(entity.id),
                    "name": entity.name,
                    "type": entity.type,
                    "description": entity.description,
                    "text_unit_ids": [str(entity.id)],
                    "community": [str(parent_entity.id)] if parent_entity else [],
                },
                title_key="name",
                short_id_key="id",
            )
            rag_entities.append(rag_entity)

        return rag_entities

    def generate_rag_relationships(
        self, project: Project
    ) -> list[GraphRAGRelationship]:
        project_entities = project.entities.all()
        project_relationships = Reference.objects.filter(
            from_entity__in=project_entities
        )
        rag_relationships = []
        for relationship in project_relationships:
            relationship_attributes = {
                "type": relationship.type,
            }
            if relationship.metadata:
                relationship_attributes.update(relationship.metadata)
            rag_relationship = GraphRAGRelationship.from_dict(
                {
                    "id": str(relationship.id),
                    "source": str(relationship.from_entity.id),
                    "target": str(relationship.to_entity.id),
                    "type": relationship.type,
                    "description": relationship.description,
                    "weight": relationship.weight,
                    "attributes": relationship_attributes,
                },
                short_id_key="id",
            )
            # rag_relationship.description_embedding = relationship.description_embedding
            rag_relationships.append(rag_relationship)

        return rag_relationships

    def generate_rag_communities_and_reports(
        self, project: Project
    ) -> tuple[list[GraphRAGCommunity], list[GraphRAGCommunityReport]]:
        communities = project.entities.filter(level__gte=1).order_by("level")
        rag_communities = []
        rag_community_reports = []

        for community in communities:

            community_entities = list(
                community.child_entities.all().values_list("id", flat=True)
            )
            data = {
                "id": str(community.id),
                "name": community.name,
                "type": community.type,
                "description": community.description,
                "level": community.level,
            }
            if community.level == 1:
                data["entity_ids"] = community_entities
            else:
                data["sub_community_ids"] = community_entities

            rag_community = GraphRAGCommunity.from_dict(
                data, title_key="name", short_id_key="id"
            )
            rag_communities.append(rag_community)

            community_report = GraphRAGCommunityReport.from_dict(
                {
                    "id": str(community.id),
                    "name": community.name,
                    "community": str(community.id),
                    "summary": community.description_summary,
                    "full_content": community.description,
                    "rank": 1
                },
                title_key="name",
                short_id_key="id",
            )
            community_report.full_content_embedding = community.description_embedding
            rag_community_reports.append(community_report)

        return rag_communities, rag_community_reports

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