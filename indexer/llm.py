import os
from typing import Dict, cast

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
            model="o1-mini",
            messages=messages,  # type: ignore
            seed=1,
        )

        return cast(str, completion.choices[0].message.content)

    @classmethod
    def summarise_reference_to_other_concept(
        cls, data: Dict[str, str]
    ) -> str:
        summarise_prompt = f"""
          Given the following reference to another concept in the code, provide a summary of how the concept is used in the code snippet.
          The reference is from {data['source_name']} of type {data['source_type']} to {data['reference_name']} with the source entity summarised as : {data['source_summary']}
          and the type of refernce is {data['reference_type']}.
          Referenced entitiy definition: {data['referenced_entity_definition'] if data.get('referenced_entity_definition') else 'Not provided'}
          Referenced entity summary: {data['referenced_entity_summary'] if data.get('referenced_entity_summary') else 'Not provided'}
        """
        messages = [Message(content=summarise_prompt, role="user")]
        completion = cls.client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages,  # type: ignore
            temperature=0,
            seed=1,
        )

        return cast(str, completion.choices[0].message.content)
   
    @classmethod
    def summarise_community(
        cls,
        community_description: str,
    ) -> tuple[str, str]:
        # Here we want to summarise the community description in 50 words
        # And also name the community
        summarise_prompt = f"""
        Look at the following community description and give a semantic summary of what it does in not more than 50 words:\n\n
        {community_description}
        """
        messages = [Message(content=summarise_prompt, role="user")]
        completion = cls.client.chat.completions.create(
            model="o1-mini",
            messages=messages,  # type: ignore
            seed=1,
        )

        description = cast(str, completion.choices[0].message.content)
        name_prompt = f"""
        Based on the description below, what would you name this community?
        If the community is clustered around a particular class, just return the 
        name of the class
        {community_description}
        """
        messages = [Message(content=name_prompt, role="user")]
        completion = cls.client.chat.completions.create(
            model="o1-mini",
            messages=messages,  # type: ignore
            seed=1,
        )

        name = cast(str, completion.choices[0].message.content)

        return name, description