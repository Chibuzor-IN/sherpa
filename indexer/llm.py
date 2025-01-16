import os
from typing import cast

from openai import OpenAI
from openai.types.beta.thread_create_params import Message

EMBEDDING_VECTOR_SIZE = 1536

class LLM:
    client = OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY"),
    )

    @classmethod
    def get_embedding_vector(cls, text: str) -> list:
        response = cls.client.embeddings.create(
            input=text,
            model="text-embedding-3-small",
            encoding_format="float",
            dimensions=EMBEDDING_VECTOR_SIZE,
        )
        embeddings = response.data
        embedding = embeddings[0].embedding

        return embedding

    @classmethod
    def summarise_entity(
        cls, entity_name: str, entity_type: str, entity_body: str
    ) -> str:
        summarise_prompt = f"""
        Look at the following {entity_type} called "{entity_name}" and give a semantic summary of what it does in not more than 50 words:\n\n
        {entity_body}
        """
        messages = [Message(content=summarise_prompt, role="user")]
        completion = cls.client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages,  # type: ignore
            temperature=0,
            seed=1,
        )

        return cast(str, completion.choices[0].message.content)
