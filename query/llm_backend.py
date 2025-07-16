import re

from collections.abc import AsyncGenerator, Generator
from typing import Any

from django.conf import settings

from tenacity import (
    AsyncRetrying,
    RetryError,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from graphrag.query.llm.base import BaseLLM, BaseLLMCallback
from graphrag.query.llm.oai.typing import (
    OPENAI_RETRY_ERROR_TYPES,
)

from ollama import AsyncClient
from ollama import Client


class GenericLLM(BaseLLM):
    def __init__(
        self,
        max_retries: int = 10,
        request_timeout: float = 180.0,
        # TODO: Investigate OPENAI_RETRY_ERROR_TYPES and how it is used
        retry_error_types: tuple[type[BaseException]] = OPENAI_RETRY_ERROR_TYPES,  # type: ignore
    ) -> None:
        self.client = Client()
        self.aclient = AsyncClient()
        self.model = settings.DEFAULT_LLM_MODEL
        self.max_retries = max_retries
        self.request_timeout = request_timeout
        self.retry_error_types = retry_error_types

    def embed(self, text_list: list[str]) -> list[list[float]]:
        response = self.client.embed(model=self.model, input=text_list)
        return response.embeddings

    async def aembed(self, text_list: list[str]) -> list[list[float]]:
        return self.embed(text_list)

    def generate(
        self,
        messages: str | list[Any],
        streaming: bool = False,
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> str:
        """Generate text."""
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        if kwargs.get("max_tokens"):
            kwargs["num_predict"] = kwargs.pop("max_tokens")

        try:
            retryer = Retrying(
                stop=stop_after_attempt(self.max_retries),
                wait=wait_exponential_jitter(max=10),
                reraise=True,
                retry=retry_if_exception_type(self.retry_error_types),
            )
            for attempt in retryer:
                with attempt:
                    return self._generate(
                        messages=messages,
                        streaming=streaming,
                        callbacks=callbacks,
                        **kwargs,
                    )
        except RetryError as e:
            self._reporter.error(
                message="Error at generate()", details={self.__class__.__name__: str(e)}
            )
            return ""
        else:
            # TODO: why not just throw in this case?
            return ""

    def stream_generate(
        self,
        messages: str | list[Any],
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> Generator[str, None, None]:
        """Generate text with streaming."""
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        if kwargs.get("max_tokens"):
            kwargs["num_predict"] = kwargs.pop("max_tokens")

        try:
            retryer = Retrying(
                stop=stop_after_attempt(self.max_retries),
                wait=wait_exponential_jitter(max=10),
                reraise=True,
                retry=retry_if_exception_type(self.retry_error_types),
            )
            for attempt in retryer:
                with attempt:
                    generator = self._stream_generate(
                        messages=messages,
                        callbacks=callbacks,
                        **kwargs,
                    )
                    yield from generator

        except RetryError as e:
            self._reporter.error(
                message="Error at stream_generate()",
                details={self.__class__.__name__: str(e)},
            )
            return
        else:
            return

    async def agenerate(
        self,
        messages: str | list[Any],
        # TODO: Actually implement streaming
        streaming: bool = False,
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> str:
        """Generate text asynchronously."""
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        if kwargs.get("max_tokens"):
            kwargs["num_predict"] = kwargs.pop("max_tokens")

        try:
            retryer = AsyncRetrying(
                stop=stop_after_attempt(self.max_retries),
                wait=wait_exponential_jitter(max=10),
                reraise=True,
                retry=retry_if_exception_type(self.retry_error_types),  # type: ignore
            )
            async for attempt in retryer:
                with attempt:
                    return await self._agenerate(
                        messages=messages,
                        streaming=streaming,
                        callbacks=callbacks,
                        **kwargs,
                    )
        except RetryError as e:
            self._reporter.error(f"Error at agenerate(): {e}")
            return ""
        else:
            # TODO: why not just throw in this case?
            return ""

    async def astream_generate(
        self,
        messages: str | list[Any],
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        """Generate text asynchronously with streaming."""
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        if kwargs.get("max_tokens"):
            kwargs["num_predict"] = kwargs.pop("max_tokens")

        try:
            retryer = AsyncRetrying(
                stop=stop_after_attempt(self.max_retries),
                wait=wait_exponential_jitter(max=10),
                reraise=True,
                retry=retry_if_exception_type(self.retry_error_types),  # type: ignore
            )
            async for attempt in retryer:
                with attempt:
                    generator = self._astream_generate(
                        messages=messages,
                        callbacks=callbacks,
                        **kwargs,
                    )
                    async for response in generator:
                        yield response
        except RetryError as e:
            self._reporter.error(f"Error at astream_generate(): {e}")
            return
        else:
            return

    def _generate(
        self,
        messages: str | list[Any],
        streaming: bool = True,
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> str:
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        response_format = kwargs.pop("response_format", None)
        if response_format:
            kwargs["format"] = "json"
        response = self.client.chat(
            model=self.model, messages=messages, stream=streaming, **kwargs
        )
        if streaming:
            full_response = ""
            while True:
                try:
                    chunk = response.__next__()  # type: ignore
                    if not chunk:
                        continue

                    delta = chunk.message.content  # type: ignore

                    full_response += delta
                    if callbacks:
                        for callback in callbacks:
                            callback.on_llm_new_token(delta)
                    if chunk.done_reason == "stop":  # type: ignore
                        break
                except StopIteration:
                    break
            cleaned_content = re.sub(
                r"<think>.*?</think>\n?", "", full_response, flags=re.DOTALL
            )
            return cleaned_content.strip()

        content = response.message.content or ""
        cleaned_content = re.sub(r"<think>.*?</think>\n?", "", content, flags=re.DOTALL)
        return cleaned_content.strip()

    def _stream_generate(
        self,
        messages: str | list[Any],
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> Generator[str, None, None]:
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        response_format = kwargs.pop("response_format", None)
        if response_format:
            kwargs["format"] = "json"
        response = self.client.chat(
            model=self.model, stream=True, messages=messages, **kwargs
        )
        for chunk in response:
            if not chunk:
                continue

            delta = chunk.message.content  # type: ignore

            yield delta

            if callbacks:
                for callback in callbacks:
                    callback.on_llm_new_token(delta)

    async def _agenerate(
        self,
        messages: str | list[Any],
        streaming: bool = True,
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> str:
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        response_format = kwargs.pop("response_format", None)
        if response_format:
            kwargs["format"] = "json"
        response = await self.aclient.chat(
            model=self.model, messages=messages, stream=streaming, **kwargs
        )
        if streaming:
            full_response = ""
            while True:
                try:
                    chunk = await response.__anext__()  # type: ignore
                    if not chunk:
                        continue

                    delta = chunk.message.content  # type: ignore

                    full_response += delta
                    if callbacks:
                        for callback in callbacks:
                            callback.on_llm_new_token(delta)
                    if chunk.done_reason == "stop":  # type: ignore
                        break
                except StopIteration:
                    break
            cleaned_content = re.sub(
                r"<think>.*?</think>\n?", "", full_response, flags=re.DOTALL
            )
            return cleaned_content.strip()

        content = response.message.content or ""
        cleaned_content = re.sub(r"<think>.*?</think>\n?", "", content, flags=re.DOTALL)
        return cleaned_content.strip()

    async def _astream_generate(
        self,
        messages: str | list[Any],
        callbacks: list[BaseLLMCallback] | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        if type(messages) == str:
            messages = [
                {
                    "content": messages,
                    "role": "user",
                }
            ]
        response_format = kwargs.pop("response_format", None)
        if response_format:
            kwargs["format"] = "json"
        response = await self.aclient.chat(
            model=self.model, messages=messages, stream=True, **kwargs
        )
        async for chunk in response:
            if not chunk:
                continue

            delta = chunk.message.content  # type: ignore

            yield delta

            if callbacks:
                for callback in callbacks:
                    callback.on_llm_new_token(delta)
