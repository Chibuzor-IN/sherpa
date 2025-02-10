import time
import json
import os

from typing import Any, Dict, List, Literal, cast

from django.conf import settings

from openai import OpenAI, AsyncOpenAI
from openai.types.beta.thread_create_params import Message

class LLM:
    client = OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY"),
    )
    aclient = AsyncOpenAI(
        api_key=os.environ.get("OPENAI_API_KEY"),
    )

    @classmethod
    def build_prompt(cls, prompt_str: str, output_format: Literal['str', 'json']='str', model='o1-mini') -> str | Dict[str, Any]:
        messages = [Message(content=prompt_str, role="user")]
        model_kwargs = {
            "model": model,
            "messages": messages,
            "seed": 1,
        }
        if output_format == 'json':
            model_kwargs['response_format'] = {"type": "json_object"}

        return model_kwargs
    

    @classmethod
    def prompt(cls, prompt_str: str, output_format: Literal['str', 'json']='str', model='o1-mini') -> str | Dict[str, Any]:
        model_kwargs = cls.build_prompt(prompt_str, output_format, model)
        completion = cls.client.chat.completions.create(**model_kwargs)
        chat_response = cast(str, completion.choices[0].message.content)

        if output_format == 'json':
            data = json.loads(chat_response)
            return data
        
        return chat_response
    
    @classmethod
    async def aprompt(cls, prompt_str: str, output_format: Literal['str', 'json']='str', model='o1-mini') -> str | Dict[str, Any]:
        model_kwargs = cls.build_prompt(prompt_str, output_format, model)
        completion = await cls.aclient.chat.completions.create(**model_kwargs)

        chat_response = cast(str, completion.choices[0].message.content)

        if output_format == 'json':
            data = json.loads(chat_response)
            return data
        
        return chat_response

    @classmethod
    def get_embedding_vectors(cls, text: List[str]) -> List[List[float]]:
        response = cls.client.embeddings.create(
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
        response = await cls.aclient.embeddings.create(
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
        Look at the following {entity_type} called "{entity_name}" and give a detailed explanation of what the entity does:\n\n
        {entity_body}
        """
        return await cls.aprompt(summarise_prompt)

    @classmethod
    async def summarise_entity_description(
        cls, entity_description: str
    ) -> str:
        summarise_prompt = f"""
        Look at the following description of an entity and give a summary of what it does in not more than 50 words:\n\n
        {entity_description}
        """
        return await cls.aprompt(summarise_prompt)
    
    @classmethod
    async def summarise_reference_to_other_concept(
        cls, data: Dict[str, str]
    ) -> str:
        summarise_prompt = f"""
          Given the following reference to another concept in the code, provide a summary of how the concept is used in the code snippet.
          The reference is from {data['source_name']} of type {data['source_type']} to {data['reference_name']} with the source entity summarised as : {data['source_summary']}
          and the type of refernce is {data['reference_type']}.
          Referenced entitiy definition: {data['referenced_entity_definition'] if data.get('referenced_entity_definition') else 'Not provided'}
          Referenced entity summary: {data['referenced_entity_summary'] if data.get('referenced_entity_summary') else 'Not provided'}
        """
        return await cls.aprompt(summarise_prompt)
   
    @classmethod
    async def summarise_reference_list_between_concepts(cls, source_entity: Dict[str, Any], target_entity: Dict[str, Any], references: List[Dict[str, Any]]) -> str:
        prompt = f"""
        Given the following reference list between two concepts, provide a summary of how the concepts are related.
        The source entity is {source_entity['name']} summarised as : {source_entity['description']}
        The target entity is {target_entity['name']} summarised as : {target_entity['description']}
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
        prompt = f"""
        Look at the following community description and give a semantic summary of what it does
        and name the community?
        Try to understand the description and come up with a concise name that captures the essence of the community
        {community_description}.
        Return a JSON object in this format {{
          'name': 'Community Name',
          'description': 'Community Description'
        }}
        """ if is_higher_level else f"""
        Look at the following community description and give a semantic summary of what it does
        and name the community?
        If the community is clustered around a particular class, just return the 
        name of the class
        {community_description}.
        Return a JSON object in this format {{
          'name': 'Community Name',
          'description': 'Community Description'
        }}
        """


        data = await cls.aprompt(prompt, output_format='json', model='gpt-4o')
        name = data['name']
        description = data['description']

        return name, description