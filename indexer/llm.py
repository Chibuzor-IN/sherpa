import asyncio
import os
import random
import weakref

from functools import cache
from typing import Any, Dict, List, Literal, Optional, Type, TypeVar, cast

import anthropic
from django.conf import settings
from openai import OpenAI, AsyncOpenAI
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

NETWORK_RETRY_ATTEMPTS = int(os.environ.get("SHERPA_LLM_NETWORK_RETRIES", "8"))
NETWORK_RETRY_MAX_DELAY = 120.0

Effort = Literal["low", "medium", "high", "xhigh", "max"]


class LLMRefusalError(Exception):
    pass


class CommunitySummary(BaseModel):
    name: str
    description: str


class LLM:
    # Cheapest current-generation Claude model; used for all chat/agent calls.
    default_model = "claude-haiku-5-5"
    max_tokens = 16000
    # Upper bound on in-flight Claude requests across the whole process. Indexing
    # fans out per entity and per reference; without a global cap the nested
    # gathers fire thousands of requests at once and time out.
    max_concurrent_requests = int(os.environ.get("SHERPA_LLM_CONCURRENCY", "32"))
    _semaphores: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()

    @classmethod
    def _semaphore(cls) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if loop not in cls._semaphores:
            cls._semaphores[loop] = asyncio.Semaphore(cls.max_concurrent_requests)
        return cls._semaphores[loop]

    @staticmethod
    def _claude_api_key() -> Optional[str]:
        # None falls back to the SDK's default credential resolution (ANTHROPIC_API_KEY, ...).
        return os.environ.get("CLAUDE_API_KEY") or None

    @classmethod
    @cache
    def client(cls) -> anthropic.Anthropic:
        return anthropic.Anthropic(api_key=cls._claude_api_key(), max_retries=4)

    @classmethod
    @cache
    def aclient(cls) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(api_key=cls._claude_api_key(), max_retries=4)

    # Embeddings stay on OpenAI: Anthropic does not offer an embeddings API.
    @staticmethod
    def _openai_api_key() -> Optional[str]:
        return (
            os.environ.get("OPENAI_API_KEY")
            if random.randint(0, 1) == 0
            else os.environ.get("OPENAI_API_KEY_2")
        )

    @classmethod
    def embedding_client(cls) -> OpenAI:
        return OpenAI(api_key=cls._openai_api_key())

    @classmethod
    def aembedding_client(cls) -> AsyncOpenAI:
        return AsyncOpenAI(api_key=cls._openai_api_key())

    @classmethod
    def build_prompt(
        cls,
        prompt_str: str,
        model: Optional[str] = None,
        effort: Effort = "low",
    ) -> Dict[str, Any]:
        return {
            "model": model or cls.default_model,
            "max_tokens": cls.max_tokens,
            "output_config": {"effort": effort},
            "messages": [{"role": "user", "content": prompt_str}],
        }

    @staticmethod
    def _check_refusal(message: Any) -> None:
        if message.stop_reason == "refusal":
            raise LLMRefusalError(str(message.stop_details))

    @classmethod
    def _text(cls, message: Any) -> str:
        cls._check_refusal(message)
        return "".join(b.text for b in message.content if b.type == "text")

    @classmethod
    def _parsed(cls, message: Any) -> Any:
        cls._check_refusal(message)
        return message.parsed_output

    @classmethod
    def prompt(
        cls,
        prompt_str: str,
        response_model: Optional[Type[T]] = None,
        model: Optional[str] = None,
        effort: Effort = "low",
    ) -> str | T:
        kwargs = cls.build_prompt(prompt_str, model, effort)
        if response_model is not None:
            return cls._parsed(
                cls.client().messages.parse(**kwargs, output_format=response_model)
            )
        return cls._text(cls.client().messages.create(**kwargs))

    @classmethod
    async def aprompt(
        cls,
        prompt_str: str,
        response_model: Optional[Type[T]] = None,
        model: Optional[str] = None,
        effort: Effort = "low",
    ) -> str | T:
        kwargs = cls.build_prompt(prompt_str, model, effort)
        for attempt in range(NETWORK_RETRY_ATTEMPTS + 1):
            try:
                async with cls._semaphore():
                    if response_model is not None:
                        return cls._parsed(
                            await cls.aclient().messages.parse(
                                **kwargs, output_format=response_model
                            )
                        )
                    return cls._text(await cls.aclient().messages.create(**kwargs))
            except (anthropic.APITimeoutError, anthropic.APIConnectionError) as error:
                if attempt == NETWORK_RETRY_ATTEMPTS:
                    raise
                delay = min(NETWORK_RETRY_MAX_DELAY, 2**attempt) * (1 + random.random())
                print(
                    f"Claude request failed ({type(error).__name__}), retry "
                    f"{attempt + 1}/{NETWORK_RETRY_ATTEMPTS} in {delay:.0f}s"
                )
                await asyncio.sleep(delay)

    @classmethod
    def get_embedding_vectors(cls, text: List[str]) -> List[List[float]]:
        response = cls.embedding_client().embeddings.create(
            input=text,
            # TODO: Move to constant
            model=settings.EMBEDDING_VECTOR_MODEL,
            encoding_format="float",
            dimensions=settings.EMBEDDING_VECTOR_SIZE,
        )
        embeddings = response.data
        return cast(List[List[float]], [item.embedding for item in embeddings])

    @classmethod
    async def aget_embedding_vectors(cls, text: List[str]) -> List[List[float]]:
        response = await cls.aembedding_client().embeddings.create(
            input=text,
            # TODO: Move to constant
            model=settings.EMBEDDING_VECTOR_MODEL,
            encoding_format="float",
            dimensions=settings.EMBEDDING_VECTOR_SIZE,
        )
        embeddings = response.data
        return cast(List[List[float]], [item.embedding for item in embeddings])

    @classmethod
    async def summarise_entity(
        cls, entity_name: str, entity_type: str, entity_body: str
    ) -> str:
        summarise_prompt = f"""
        Look at the following {entity_type} called "{entity_name}" and give a summary of what it does in not more than 50 words:\n\n
        {entity_body}
        """
        return await cls.aprompt(summarise_prompt)

    @classmethod
    async def summarise_reference_to_other_concept(cls, data: Dict[str, str]) -> str:
        summarise_prompt = f"""
          Given the following reference to another concept in the code, provide a summary of how the concept is used in the code snippet in not more than 30 words.
          The reference is from {data["source_name"]} of type {data["source_type"]} to {data["referenced_entity_name"]} of type {data["referenced_entity_type"]}
          and the type of reference is {data["reference_type"]}.
          Source entitiy definition: {data["source_definition"] if data.get("source_definition") else "Not provided"}
          Source entity summary: {data["source_summary"] if data.get("source_summary") else "Not provided"}
        """
        return await cls.aprompt(summarise_prompt)

    @classmethod
    async def summarise_reference_list_between_concepts(
        cls,
        source_entity: Dict[str, Any],
        target_entity: Dict[str, Any],
        references: List[Dict[str, Any]],
    ) -> str:
        prompt = f"""
        Given the following reference list between two concepts, provide a summary of how the concepts are related in not more than 50 words.
        The source entity is {source_entity["name"]} summarised as : {source_entity["description"]}
        The target entity is {target_entity["name"]} summarised as : {target_entity["description"]}
        The references are:
        {references}
        """

        return await cls.aprompt(prompt)

    @classmethod
    async def summarise_community(
        cls,
        community_description: str,
        is_higher_level: bool = False,
    ) -> tuple[str, str]:
        # Here we want to summarise the community description in 50 words
        # And also name the community
        prompt = (
            f"""
        Below are the sub-communities that together make up one larger community in a codebase, found by
        clustering its code graph. Each sub-community's name and summary were written on their own, as if it
        were the whole thing, so each one reads like a complete description. It isn't: it is one part.
        Most list their size and main folders, largest first, and some list references to the others.

        Describe the larger community they form together, not any one of them:
        - Find the theme they share, weighting each sub-community by its size, so a large one shapes the
          summary more than a small one.
        - Don't reuse one sub-community's name or summary for the whole unless that sub-community makes up
          most of it.
        - If they don't share one theme, name the main parts in order of size.
        Give a summary of not more than 50 words and a concise name of at most 6 words for the larger community.

        Sub-communities:
        {community_description}
        """
            if is_higher_level
            else f"""
        Look at the following community description and give a semantic summary of what it does in not more than 50 words
        and name the community
        If the community is clustered around a particular class, just return the
        name of the class
        {community_description}.
        """
        )

        data = cast(
            CommunitySummary,
            await cls.aprompt(prompt, response_model=CommunitySummary),
        )
        return data.name, data.description or community_description

    @classmethod
    async def summarise_project(cls, project_name: str, areas: str) -> str:
        """Overview of a whole project from its top-level communities (largest first)."""
        prompt = f"""
        These are the top-level areas of the codebase "{project_name}", found by clustering its code graph,
        largest first, each with its size and main folders. Each area's summary was written on its own.
        Write an overview of what the project is and how these areas fit together in not more than 100 words,
        weighting each area by its size. Leave out areas too small to matter.

        {areas}
        """
        return cast(str, await cls.aprompt(prompt))
