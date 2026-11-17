import inspect
import json

from typing import Any, Awaitable, Callable, Dict, List, Optional

from django.db import transaction
from django.db.models import DecimalField, ExpressionWrapper, F, Q
from django.contrib.postgres.search import SearchVector, SearchQuery, SearchRank

from indexer.constants import FILE_READ_LINE_LIMIT
from indexer.llm import LLM
from indexer.models import Conversation, ConversationTurn, Entity, Reference

from indexer.parser.selector import DynamicParserSelector

from pgvector.django import CosineDistance
from pydantic import BaseModel


# Marks ConversationTurn.metadata written in Anthropic Messages format, so older
# OpenAI-format turns can be told apart when replaying history.
PROVIDER_KEY = "provider"
PROVIDER = "anthropic"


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
    """Loads and stores a conversation as Anthropic message params."""

    def __init__(self, session_id: int):
        self.session_id = session_id
        self.conversation = Conversation.objects.get(pk=session_id)

    def get_messages(self, max_exchanges: int = 5) -> List[Dict[str, Any]]:
        """
        Return the last `max_exchanges` user questions and everything after each,
        as a valid message list (always starts on a plain user message, so
        tool_use / tool_result pairs are never split).
        """
        turns = list(self.conversation.turns.order_by("created_at", "pk"))
        question_idx = [
            i
            for i, t in enumerate(turns)
            if t.role == ConversationTurn.ConversationRole.USER
            and t.turn_type == ConversationTurn.TurnType.MESSAGE
        ]
        if not question_idx:
            return []
        turns = turns[question_idx[-max_exchanges:][0] :]

        messages = []
        for turn in turns:
            meta = turn.metadata or {}
            if meta.get(PROVIDER_KEY) == PROVIDER:
                messages.append({"role": meta["role"], "content": meta["content"]})
            elif turn.turn_type == ConversationTurn.TurnType.MESSAGE and turn.content:
                # Legacy (OpenAI-format) turn: replay its text only.
                messages.append({"role": turn.role, "content": turn.content})
        return messages

    def add_messages(self, messages: List[Dict[str, Any]]) -> None:
        turns = []
        for message in messages:
            content = message["content"]
            role = ConversationTurn.ConversationRole(message["role"])
            if isinstance(content, str):
                turn_type = ConversationTurn.TurnType.MESSAGE
                text = content
            elif any(b.get("type") == "tool_use" for b in content):
                turn_type = ConversationTurn.TurnType.FUNCTION_CALL
                text = None
            elif any(b.get("type") == "tool_result" for b in content):
                turn_type = ConversationTurn.TurnType.FUNCTION_CALL_OUTPUT
                text = None
            else:
                turn_type = ConversationTurn.TurnType.MESSAGE
                text = "".join(
                    b.get("text", "") for b in content if b.get("type") == "text"
                )
            turns.append(
                ConversationTurn(
                    conversation=self.conversation,
                    role=role,
                    content=text,
                    turn_type=turn_type,
                    metadata={
                        PROVIDER_KEY: PROVIDER,
                        "role": message["role"],
                        "content": content,
                    },
                )
            )
        with transaction.atomic():
            ConversationTurn.objects.bulk_create(turns)


class Tool:
    def __init__(
        self,
        name: str,
        description: str,
        properties: Dict[str, Any],
        required: List[str],
        fn: Callable[..., Any | Awaitable[Any]],
    ):
        self.name = name
        self.fn = fn
        self.definition = {
            "name": name,
            "description": description,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        }

    async def run(self, tool_input: Dict[str, Any]) -> str:
        result = self.fn(**tool_input)
        if inspect.isawaitable(result):
            result = await result
        return json.dumps(_to_jsonable(result))


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    return value


ENTITY_ID_SCHEMA = {"entity_id": {"type": "integer", "description": "The entity ID."}}


class QueryAgent:
    project_id: int = None
    max_iterations = 25
    max_tokens = 16000

    SYSTEM_PROMPT = (
        "You are a helpful senior developer that deeply understands a codebase.\n"
        "You see the codebase as a hierarchical knowledge graph of entities and references between them, with "
        "level 0 entities being raw code elements(classes/functions/interfaces etc) and higher level entities "
        "being communities of entities in the previous level.\n"
        "Files are entities too: a level-1 entity of type 'file' groups the top-level entities defined in that file, "
        "and reading its code returns the whole file.\n"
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
    )
    # TODO
    # - Add support for adding references to entities in the answer
    # - Add more formatting instructions

    def __init__(self, project_id: int):
        self.project_id = project_id
        self.tools = {t.name: t for t in self.get_tools()}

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

    # --- tool implementations -------------------------------------------------

    async def search_entities_by_embedding(
        self, query: str, k: int = 5
    ) -> list[EntityModel]:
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
        return [QueryAgent.serialize_entity(e) for e in entity_by_similarity]

    def search_entities_by_tokens(self, tokens: list[str]) -> list[EntityModel]:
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
        )[:10]
        return [QueryAgent.serialize_entity(e) for e in entity_by_tokens]

    def get_children_entities(self, entity_id: int) -> list[EntityModel]:
        entity = Entity.objects.get(pk=entity_id, project_id=self.project_id)
        return [QueryAgent.serialize_entity(c) for c in entity.child_entities.all()]

    def get_parent_entity(self, entity_id: int) -> Optional[EntityModel]:
        entity = Entity.objects.get(pk=entity_id, project_id=self.project_id)
        if entity.parent_entity:
            return QueryAgent.serialize_entity(entity.parent_entity)
        return None

    def get_entity_relationships(self, entity_id: int) -> list[Dict[str, Any]]:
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
                {
                    "entity": QueryAgent.serialize_entity(related_entity).model_dump(),
                    "reference": QueryAgent.serialize_reference(reference).model_dump(),
                }
            )
        return relationships

    def read_entity_code(self, entity_id: int) -> str:
        entity = Entity.objects.get(
            Q(level=0) | Q(type=Entity.Type.FILE),
            pk=entity_id,
            project_id=self.project_id,
        )
        if entity.type == Entity.Type.FILE:
            with open(entity.full_path, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
            limit = FILE_READ_LINE_LIMIT
            if len(lines) <= limit:
                return "\n".join(lines)
            return (
                "\n".join(lines[:limit])
                + f"\n... (file cut at {limit} of {len(lines)} lines)"
            )
        parser = DynamicParserSelector.select_parser(entity.full_path)
        return parser.get_lines(entity.start_line, entity.end_line)

    def get_tools(self) -> List[Tool]:
        return [
            Tool(
                "search_entities_by_embedding",
                "Get the top k entities by embedding similarity to the query.",
                {
                    "query": {
                        "type": "string",
                        "description": "Query rewritten for embedding similarity search.",
                    },
                    "k": {
                        "type": "integer",
                        "description": "Number of entities to return (default 5).",
                    },
                },
                ["query"],
                self.search_entities_by_embedding,
            ),
            Tool(
                "search_entities_by_tokens",
                "Get entities by full-text searching for tokens in their names or descriptions.",
                {
                    "tokens": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Tokens to search for.",
                    }
                },
                ["tokens"],
                self.search_entities_by_tokens,
            ),
            Tool(
                "get_children_entities",
                "Get the child entities of a given entity.",
                ENTITY_ID_SCHEMA,
                ["entity_id"],
                self.get_children_entities,
            ),
            Tool(
                "get_parent_entity",
                "Get the parent entity of a given entity, or null if it has none.",
                ENTITY_ID_SCHEMA,
                ["entity_id"],
                self.get_parent_entity,
            ),
            Tool(
                "get_entity_relationships",
                "Get the entities related to a given entity, with the reference describing each relationship.",
                ENTITY_ID_SCHEMA,
                ["entity_id"],
                self.get_entity_relationships,
            ),
            Tool(
                "read_entity_code",
                "Read the source code of a level-0 entity, or the whole file for a file entity.",
                ENTITY_ID_SCHEMA,
                ["entity_id"],
                self.read_entity_code,
            ),
        ]

    # Final replies are constrained to this schema (Claude structured outputs),
    # so they always parse into QueryAnswer.
    ANSWER_FORMAT = {
        "type": "json_schema",
        "schema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": "The answer to the question.",
                },
                "relevant_entity_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "IDs of the entities that are relevant to the answer.",
                },
            },
            "required": ["text", "relevant_entity_ids"],
            "additionalProperties": False,
        },
    }

    async def _run_tool(self, block: Any) -> Dict[str, Any]:
        tool = self.tools.get(block.name)
        try:
            if tool is None:
                raise ValueError(f"Unknown tool: {block.name}")
            content = await tool.run(block.input)
            return {"type": "tool_result", "tool_use_id": block.id, "content": content}
        except Exception as e:
            return {
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": f"Error: {e}",
                "is_error": True,
            }

    async def query(self, query: str, conversation_id: int) -> QueryAnswer:
        """
        Answer `query` using the tools, continuing the stored conversation.
        """
        session = ChatSession(conversation_id)
        history = session.get_messages()
        new_messages: List[Dict[str, Any]] = [{"role": "user", "content": query}]
        tool_defs = [t.definition for t in self.tools.values()]
        client = LLM.aclient()

        response = None
        for _ in range(self.max_iterations):
            response = await client.messages.create(
                model=LLM.default_model,
                max_tokens=self.max_tokens,
                system=self.SYSTEM_PROMPT,
                tools=tool_defs,
                output_config={"format": self.ANSWER_FORMAT},
                cache_control={"type": "ephemeral"},
                messages=history + new_messages,
            )
            assistant_content = [
                b.model_dump(mode="json", exclude_none=True) for b in response.content
            ]
            new_messages.append({"role": "assistant", "content": assistant_content})

            if response.stop_reason == "pause_turn":
                continue
            if response.stop_reason != "tool_use":
                break

            tool_results = [
                await self._run_tool(b)
                for b in response.content
                if b.type == "tool_use"
            ]
            new_messages.append({"role": "user", "content": tool_results})
        else:
            # Ran out of iterations while still calling tools: close the turn
            # cleanly so the stored history stays valid.
            text = "I couldn't finish looking into that. Could you narrow the question down?"
            new_messages.append({"role": "assistant", "content": text})
            session.add_messages(new_messages)
            return QueryAnswer(text=text, relevant_entity_ids=[])

        if response.stop_reason == "refusal":
            answer = QueryAnswer(
                text="I can't help with that request.", relevant_entity_ids=[]
            )
            new_messages[-1] = {"role": "assistant", "content": answer.text}
        else:
            raw = "".join(b.text for b in response.content if b.type == "text")
            try:
                answer = QueryAnswer.model_validate_json(raw)
            except ValueError:
                # Only if the reply was cut off (stop_reason "max_tokens").
                answer = QueryAnswer(text=raw, relevant_entity_ids=[])

        session.add_messages(new_messages)
        return answer
