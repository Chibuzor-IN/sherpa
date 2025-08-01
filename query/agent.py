from typing import List, Optional, cast

from agents import Agent, TResponseInputItem, function_tool, Runner
from openai.types.responses.response_input_item_param import Message


from django.db.models import DecimalField, ExpressionWrapper, F, Q
from django.contrib.postgres.search import SearchVector, SearchQuery, SearchRank

from indexer.llm import LLM
from indexer.models import Conversation, ConversationTurn, Entity, Reference

from indexer.parser.selector import DynamicParserSelector

from pgvector.django import CosineDistance
from pydantic import BaseModel


class EntityModel(BaseModel):
    id: int
    name: str
    description: str
    description_summary: str
    level: int
    type: str
    parent_id: Optional[int]
    child_entity_ids: list[int]


class ReferenceModel(BaseModel):
    id: int
    from_entity_id: int
    to_entity_id: int
    description: str
    type: str


class QueryAnswer(BaseModel):
    text: str
    relevant_entity_ids: List[int]


class ChatSession:
    def __init__(self, session_id: int):
        self.session_id = session_id
        self.conversation = Conversation.objects.get(pk=session_id)

    async def get_items(self, limit: int | None = None) -> List[TResponseInputItem]:
        # Retrieve conversation history for the session
        return self.conversation.get_serialized_recent_turns(limit)

    async def add_items(self, items: List[TResponseInputItem]) -> None:
        turns = []
        for item in items:
            item_type = item.get("type", "message")
            match item_type:
                case "message":
                    message_item = cast(Message, item)
                    role = (
                        ConversationTurn.ConversationRole.USER
                        if message_item["role"] == "user"
                        else ConversationTurn.ConversationRole.ASSISTANT
                    )
                    content = message_item["content"]
                    content_str = (
                        content
                        if isinstance(content, str)
                        else content[0].get("text", "")
                    )
                    turns.append(
                        ConversationTurn(
                            conversation=self.conversation,
                            role=role,
                            content=content_str,
                            turn_type=ConversationTurn.TurnType.MESSAGE,
                            metadata=message_item
                            if role == ConversationTurn.ConversationRole.ASSISTANT
                            else None,
                        )
                    )
                case "function_call_output":
                    turns.append(
                        ConversationTurn(
                            conversation=self.conversation,
                            role=ConversationTurn.ConversationRole.ASSISTANT,
                            metadata=item,
                            turn_type=ConversationTurn.TurnType.FUNCTION_CALL_OUTPUT,
                        )
                    )
                case "function_call":
                    turns.append(
                        ConversationTurn(
                            conversation=self.conversation,
                            role=ConversationTurn.ConversationRole.ASSISTANT,
                            metadata=item,
                            turn_type=ConversationTurn.TurnType.FUNCTION_CALL,
                        )
                    )
                case _:
                    raise ValueError(f"Unsupported item type: {type(item)}")

        ConversationTurn.objects.bulk_create(turns)

    async def pop_item(self) -> TResponseInputItem | None:
        # Remove and return the most recent item from the session
        last_item = self.conversation.get_recent_turns(1)
        if not last_item:
            return None

        last_item.delete()
        serialized_turns = Conversation.serialize_turns(last_item)
        return serialized_turns[0]

    async def clear_session(self) -> None:
        # Clear all items for the session
        self.conversation.delete()


class QueryAgent:
    project_id: int = None

    def __init__(self, project_id: int):
        self.project_id = project_id

    @staticmethod
    def serialize_entity(entity: Entity) -> EntityModel:
        return EntityModel(
            id=entity.pk,
            name=entity.name,
            description=entity.description,
            description_summary=entity.description_summary,
            level=entity.level,
            type=entity.type,
            parent_id=entity.parent_id,
            child_entity_ids=entity.child_entity_ids,
        )

    @staticmethod
    def serialize_reference(reference: Reference) -> ReferenceModel:
        return ReferenceModel(
            id=reference.pk,
            from_entity_id=reference.from_entity_id,
            to_entity_id=reference.to_entity_id,
            description=reference.description,
            type=reference.type,
        )

    def get_search_entities_by_embedding_tool(self):
        @function_tool
        async def search_entities_by_embedding(
            query: str,
            k: int = 5,
        ) -> list[EntityModel]:
            """
            Get the top k entities by embedding similarity from the query.

            Args:
                query (str): The input query to extract entities from.
                k (int): The number of top entities to return.

            Returns:
                list[str]: A list of top k entities.
            """
            query_embedding = (await LLM.aget_embedding_vectors([query]))[0]
            entities_qs = Entity.objects.filter(project_id=self.project_id)
            entity_by_similarity = (
                entities_qs.annotate(
                    description_distance=CosineDistance(
                        "description_embedding", query_embedding
                    ),
                    summary_distance=CosineDistance(
                        "description_summary_embedding", query_embedding
                    ),
                )
                .annotate(
                    combined_distance=ExpressionWrapper(
                        F("description_distance") + F("summary_distance"),
                        output_field=DecimalField(),
                    )
                )
                .order_by("combined_distance")[:k]
            )

            return [
                QueryAgent.serialize_entity(entity) for entity in entity_by_similarity
            ]

        return search_entities_by_embedding

    def get_search_entities_by_tokens_tool(self):
        @function_tool
        def search_entities_by_tokens(tokens: list[str]) -> list[EntityModel]:
            """
            Get entities by searching for tokens in their names or descriptions.

            Args:
                tokens (list[str]): The list of tokens to search for.

            Returns:
                list[EntityModel]: A list of entities that match the tokens.
            """
            entities_qs = Entity.objects.filter(project_id=self.project_id)
            vector = (
                SearchVector("name", weight="A")
                + SearchVector("description_summary", weight="B")
                + SearchVector("description", weight="C")
            )
            query = SearchQuery(" | ".join(tokens))

            entity_by_tokens = (
                entities_qs.annotate(rank=SearchRank(vector, query))
                .filter(rank__gt=0.1)
                .order_by("-rank")
            )
            entity_by_tokens = entity_by_tokens[:10]

            return [QueryAgent.serialize_entity(entity) for entity in entity_by_tokens]

        return search_entities_by_tokens

    def get_children_entities_tool(self):
        @function_tool
        def get_children_entities(entity_id: int) -> list[EntityModel]:
            """
            Get child entities of a given entity.

            Args:
                entity_id (int): The ID of the entity to get children for.
            Returns:
                list[EntityModel]: A list of child entities.
            """
            entity = Entity.objects.get(pk=entity_id, project_id=self.project_id)
            child_entities = entity.child_entities.all()
            return [QueryAgent.serialize_entity(child) for child in child_entities]

        return get_children_entities

    def get_parent_entity_tool(self):
        @function_tool
        def get_parent_entity(entity_id: int) -> Optional[EntityModel]:
            """
            Get the parent entity of a given entity.

            Args:
                entity_id (int): The ID of the entity to get the parent for.
            Returns:
                Optional[EntityModel]: The parent entity if it exists, otherwise None.
            """
            entity = Entity.objects.get(pk=entity_id, project_id=self.project_id)
            if entity.parent_entity:
                return QueryAgent.serialize_entity(entity.parent_entity)
            return None

        return get_parent_entity

    def get_entity_relationships_tool(self):
        @function_tool
        def get_entity_relationships(entity_id: int) -> list[EntityModel]:
            """
            Get relationships for a given entity.

            Args:
                entity_id (int): The ID of the entity to get relationships for.
            Returns:
                list[Tuple[EntityModel, ReferenceModel]]: A list of tuples containing entities and their relationships to the given entity.
            """

            references = Reference.objects.filter(
                Q(from_entity_id=entity_id) | Q(to_entity_id=entity_id),
            )
            relationships = []
            for reference in references:
                if reference.from_entity.pk == entity_id:
                    related_entity = reference.to_entity
                else:
                    related_entity = reference.from_entity

                relationships.append(
                    (
                        QueryAgent.serialize_entity(related_entity),
                        QueryAgent.serialize_reference(reference),
                    )
                )

            return relationships

        return get_entity_relationships

    def get_read_entity_code_tool(self):
        @function_tool
        def read_entity_code(entity_id: int) -> str:
            """
            Read the code of a given entity.

            Args:
                entity_id (int): The ID of the entity to read code for.
            Returns:
                str: The code of the entity.
            """
            entity = Entity.objects.get(
                pk=entity_id, project_id=self.project_id, level=0
            )
            parser = DynamicParserSelector.select_parser(entity.full_path)
            entity_code = parser.get_lines(entity.start_line, entity.end_line)
            return entity_code

        return read_entity_code

    def get_query_agent(self) -> Agent:
        """
        Create and return a QueryAgent with the necessary tools.

        Returns:
            Agent: An instance of QueryAgent with the required tools.
        """
        tools = [
            self.get_search_entities_by_embedding_tool(),
            self.get_search_entities_by_tokens_tool(),
            self.get_children_entities_tool(),
            self.get_parent_entity_tool(),
            self.get_entity_relationships_tool(),
            self.get_read_entity_code_tool(),
        ]

        system_prompt = (
            "You are a helpful senior developer that deeply understands a codebase.\n"
            "You see the codebase as a hierarchical knowledge graph of entities and references between them, with "
            "level 0 entities being raw code elements(classes/functions/interfaces etc) and higher level entities "
            "being communities of entities in the previous level.\n"
            "You answer your colleague's questions ranging from high-level questions about submodules "
            "to specific implementation details relating to the codebase with accuracy and precision; "
            "You do this by \n"
            "- Understanding what your colleague wants\n"
            "- Searching for the relevant part of the codebase by\n"
            "  1. Rewriting their query to be a better fit for embedding similarity based searches\n"
            "  2. Generating a list of tokens for basic text search from their query\n"
            "  Then using these as inputs to your tools \n"
            "- Decide if you need more information about the entities like using the code reading tool, "
            "  exploring nearby nodes and edges, looking up parent or child entities to answer the question\n"
            "- Synthesizing the information you found into a concise answer\n"
            "- If you are not sure about the answer, you ask for more information from your colleague\n"
            "- If you are not able to find the answer, you let your colleague know\n"
            "- For every answer, ensure you answer only the question asked and nothing more.\n"
            "- Your responses should be in the form of a JSON object with the following fields:\n"
            "  - 'answer': The answer to the question\n"
            "  - 'relevant_entity_ids': A list of IDs of entities that are relevant to the answer\n"
        )
        # TODO
        # - Add support for adding references to entities in the answer
        # - Add more formatting instructions

        return Agent(
            name="QueryAgent",
            instructions=system_prompt,
            tools=tools,
            model=LLM.default_model,
            output_type=QueryAnswer,
        )

    async def query(self, query: str, conversation_id: int) -> QueryAnswer:
        """
        Run the QueryAgent with the provided query.

        Args:
            query (str): The query to run against the QueryAgent.

        Returns:
            str: The response from the QueryAgent.
        """
        agent = self.get_query_agent()
        session = ChatSession(conversation_id)
        result = await Runner.run(agent, input=query, session=session)
        return cast(QueryAnswer, result.final_output)
