from graphrag.model.community import Community as GraphRAGCommunity
from graphrag.model.community_report import CommunityReport as GraphRAGCommunityReport
from graphrag.model.entity import Entity as GraphRAGEntity
from graphrag.model.relationship import Relationship as GraphRAGRelationship
from graphrag.model.text_unit import TextUnit as GraphRAGTextUnit

from indexer.models import Project, Reference
from indexer.parser.selector import DynamicParserSelector


class GraphRAGAdapter:
    def generate_text_units(self, project: Project) -> list[GraphRAGTextUnit]:
        project_entities = project.entities.filter(level=0)
        rag_text_units = []
        parsers = {}
        for entity in project_entities:
            parser = parsers.get(
                entity.full_path, DynamicParserSelector.select_parser(entity.full_path)
            )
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
            rag_relationship.description_embedding = (
                relationship.description_embedding.tolist()
            )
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
                    "rank": 1,
                },
                title_key="name",
                short_id_key="id",
            )
            community_report.full_content_embedding = (
                community.description_embedding.tolist()
            )
            rag_community_reports.append(community_report)

        return rag_communities, rag_community_reports
