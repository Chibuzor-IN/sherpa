
from typing import Any

from graphrag.query.llm.base import BaseTextEmbedding

class TextEmbedding(BaseTextEmbedding):
    def embed(self, text: str, **kwargs: Any) -> list[float]:
        """Embed a text string."""

    async def aembed(self, text: str, **kwargs: Any) -> list[float]:
        """Embed a text string asynchronously."""