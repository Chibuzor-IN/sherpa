from typing import Any
from graphrag.model.types import TextEmbedder
from graphrag.vector_stores.base import (
    BaseVectorStore,
    VectorStoreDocument,
    VectorStoreSearchResult,
)


from pgvector.django import CosineDistance  # type: ignore

from indexer.models import Project
from indexer.parser.base import TreeSitterParser
from indexer.parser.selector import DynamicParserSelector


class VectorStore(BaseVectorStore):
    def __init__(self, *args, **kwargs):
        project_id = kwargs.pop("project_id")
        self.project = Project.objects.get(id=project_id)
        self.entities = self.project.entities.filter(level=0)
        self.id_filter_list = []
        self.parsers = {}

    def _get_parser_for_entity(self, entity_id: int) -> TreeSitterParser:
        entity = self.project.entities.get(id=entity_id)
        parser = self.parsers.get(
            entity.full_path, DynamicParserSelector.select_parser(entity.full_path)
        )
        self.parsers[entity.full_path] = parser

        return parser

    def connect(self, **kwargs: Any) -> None:
        """Connect to vector storage."""
        raise NotImplementedError

    def load_documents(self, _documents: list[Any], _overwrite: bool = True) -> None:
        """Load documents into the vector-store."""
        raise NotImplementedError

    def similarity_search_by_vector(
        self, query_embedding: list[float], k: int = 10, **kwargs: Any
    ) -> list[VectorStoreSearchResult]:
        """Perform ANN search by vector."""
        candidate_entities = (
            self.entities.filter(id__in=self.id_filter_list)
            if self.id_filter_list
            else self.entities
        )
        top_k_relevant_entities = candidate_entities.annotate(
            distance=CosineDistance("description_embedding", query_embedding)
        ).order_by("distance")[:k]

        result = []
        for entity in top_k_relevant_entities:
            parser = self._get_parser_for_entity(entity.id)
            text = parser.get_lines(entity.start_line, entity.end_line)
            entity_result = VectorStoreSearchResult(
                document=VectorStoreDocument(
                    id=str(entity.id),
                    text=text,
                    vector=entity.description_embedding.tolist(),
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
            return VectorStoreDocument(
                id=id,
                text=text,
                vector=entity.description_embedding.tolist(),
                attributes={"type": entity.type},
            )

        return VectorStoreDocument(id=id, text=None, vector=None)
