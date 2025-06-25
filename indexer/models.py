import asyncio
import hashlib
import time
import igraph
import leidenalg as la
import os

from typing import Dict, List, Optional, Tuple, cast

from django.conf import settings
from django.db import models
from django.db.models import Q, OuterRef, Exists, QuerySet

from pgvector.django import VectorField # type: ignore

from indexer.constants import ReferenceTypeChoices
from indexer.llm import LLM
from indexer.parser.base import TreeSitterParser
from indexer.parser.selector import DynamicParserSelector
from indexer.reference_finder import ReferenceFinder
from indexer.utils import asyncify_iter, compute_resolution_param, hexify_string, semaphored_routine

def default_ignore_list_callable():
    return ["__pycache__", ".git", "migrations", "env", "node_modules"]

class Project(models.Model):
    name = models.CharField(max_length=255)
    root_dir = models.CharField(max_length=4096)
    ignore_list = models.JSONField(default=default_ignore_list_callable)
    git_origin_digest = models.CharField(max_length=4096, null=True)

    class LanguageTypeChoices(models.TextChoices):
        PYTHON = 'py', 'Python'
        JAVASCRIPT = 'js', 'JavaScript'
        TYPESCRIPT = 'ts', 'TypeScript'
        TSX = 'tsx', 'TypeScript React'
        JSX = 'jsx', 'JavaScript React'

    language_type = models.CharField(max_length=200, choices=LanguageTypeChoices.choices, default=LanguageTypeChoices.PYTHON)
    
    parser_map = dict()
    reference_finder = None

    async def parse_project(self):
        """
        Parse the project and generate entities.
        """
        self.reference_finder = ReferenceFinder(self.name, self.root_dir, self.language_type)
        # time the parsing process
        start_time = time.perf_counter()
        generated_entities = await self.parse_folder('')
        Entity.objects.bulk_create(generated_entities)
        print('PARSED FOLDERS AND FILES IN:', time.perf_counter() - start_time)
        await self.generate_references()
        print('GENERATED REFERENCES IN:', time.perf_counter() - start_time)

        self.reference_finder.cleanup()
        
        level = 0
        rolled_up = await self.rollup_graph(level)
        while rolled_up:
            level += 1
            rolled_up = await self.rollup_graph(level)
        print('ROLLED UP GRAPH IN:', time.perf_counter() - start_time)

        project_entity_ids = list(Entity.objects.filter(project=self).values_list('id', flat=True))
        project_reference_ids = list(Reference.objects.filter(from_entity__project=self).values_list('id', flat=True))

        await Entity.batch_set_embedding_vectors(project_entity_ids)
        await Reference.batch_set_embedding_vectors(project_reference_ids)

    async def parse_folder(self, folder_path, generate_entities_semaphore=None) -> List['Entity']:
        """
        Parse a folder and generate entities.
        """
        folder_full_path = os.path.join(self.root_dir, folder_path)
        dir_items = [item for item in os.listdir(folder_full_path) if item not in self.ignore_list]
        base_semaphore = asyncio.Semaphore(100)
        active_semaphore = generate_entities_semaphore or base_semaphore

        folder_tasks = []
        file_tasks = []
        for item in dir_items:
            item_path = os.path.join(folder_full_path, item)
            if os.path.isdir(item_path):
                folder_tasks.append(asyncio.create_task(self.parse_folder(item_path, active_semaphore)))
            elif DynamicParserSelector.is_supported_extension(item_path):
                relative_path = os.path.relpath(item_path, self.root_dir)
                full_path = os.path.join(self.root_dir, relative_path)
                self.reference_finder.index_file(full_path)
                semaphored_generate_entities_function = semaphored_routine(active_semaphore, Entity.generate_entities_at_file_path)
                file_tasks.append(asyncio.create_task(semaphored_generate_entities_function(self, relative_path)))

        folder_futures = asyncio.gather(*folder_tasks)
        file_futures = asyncio.gather(*file_tasks)

        folder_results = await folder_futures
        file_results = await file_futures

        all_results = folder_results + file_results
        flattened_results = [
            inner_item 
            for outer_item in all_results 
            for inner_item in outer_item
        ]

        return flattened_results

    def dry_parse_folder(self, folder_path):
        """
        Parse a folder and generate entities.
        """
        folder_full_path = os.path.join(self.root_dir, folder_path)
        dir_items = [item for item in os.listdir(folder_full_path) if item not in self.ignore_list]

        for item in dir_items:
            item_path = os.path.join(folder_full_path, item)
            if os.path.isdir(item_path):
                self.dry_parse_folder(item_path)
            elif DynamicParserSelector.is_supported_extension(item_path):
                relative_path = os.path.relpath(item_path, self.root_dir)
                full_path = os.path.join(self.root_dir, relative_path)
                self.reference_finder.index_file(full_path)

    async def generate_references(self):
      entities = Entity.objects.filter(project=self)
      entity_by_path_and_line = {(entity.file_path, entity.start_line): entity for entity in entities}

      tasks = []
      semaphore = asyncio.Semaphore(200)
      for entity in entities:
          semaphored_generate_references = semaphored_routine(semaphore, entity.generate_references)
          tasks.append(asyncio.create_task(semaphored_generate_references(entity_by_path_and_line=entity_by_path_and_line, reference_finder=self.reference_finder)))
      
      references = await asyncio.gather(*tasks) 
      flattened_references = [
          reference 
          for entity_references in references 
          for reference in entity_references
      ]
      Reference.objects.bulk_create(flattened_references)

    def level_to_graph(self, level: int):
        level_graph = igraph.Graph(directed=True)
        entities = Entity.objects.filter(project=self, level=level)
        entity_ids = list(entities.values_list('id', flat=True))
        entity_id_to_index_map = {}
        index_to_entity_id_map = {}
        for index, entity_id in enumerate(entity_ids):
            entity_id_to_index_map[entity_id] = index
            index_to_entity_id_map[index] = entity_id
                                          
        references = Reference.objects.filter(Q(from_entity__in=entity_ids) | Q(to_entity__in=entity_ids)).distinct()
        reference_edge_pairs = [(entity_id_to_index_map[from_id], entity_id_to_index_map[to_id]) for (from_id, to_id) in references.values_list('from_entity_id', 'to_entity_id')]
        pair_weights = []
        for reference in references:
            pair_weights.append(reference.weight)

        level_graph.add_vertices(entity_ids)
        level_graph.add_edges(reference_edge_pairs)
        level_graph.es['weight'] = pair_weights

        return {
            'graph': level_graph,
            'labels': [entity.name for entity in entities],
            'entity_id_to_index_map': entity_id_to_index_map,
            'index_to_entity_id_map': index_to_entity_id_map
        }

    async def parse_partition(self, entity_ids: List[int], level: int, community_name_override: Optional['str']=None, child_entities_override: Optional[QuerySet['Entity']]=None) -> 'Entity':
          partition_entities = Entity.objects.filter(id__in=entity_ids)
          partition_references = Reference.objects.filter(from_entity__in=entity_ids, to_entity__in=entity_ids).distinct()
          reference_summaries_map = {}
          for reference in partition_references:
              if reference.from_entity_id not in reference_summaries_map:
                  reference_summaries_map[reference.from_entity_id] = []
              reference_summaries_map[reference.from_entity_id].append(reference.description)

          # We want to generate a text description for the community
          # by concatenating the descriptions of the entities in the community and 
          # the references between them.
          # We then summarise the text description using the LLM and also name the community
          # using the LLM
          description = ""
          for entity in partition_entities:
              description += entity.summary
              if entity.id in reference_summaries_map:
                  description += "\nReferences:" + "\n".join(reference_summaries_map[entity.id])
              description += "\n\n"

          community_name, community_description = await LLM.summarise_community(description, is_higher_level=level > 0)
          new_level = level + 1
          community, _ = Entity.objects.get_or_create(
              project=self,
              name=community_name_override or community_name,
              description=community_description,
              description_summary=await LLM.summarise_entity_description(community_description),
              level=new_level,
              type=Entity.Type.HIGHER_LEVEL_ENTITY
          )
          child_entities = child_entities_override or partition_entities
          community.child_entities.set(child_entities)
          return community
    
    async def partition_wise_rollup(self, level: int) -> bool:
        # To rollup a graph, we need to detect communities in the graph
        # and then create a new entity for each community
        # by combining the entities in the community

        level_data = self.level_to_graph(level)
        level_graph = level_data['graph']
        index_to_entity_id_map = level_data['index_to_entity_id_map']

        node_count = level_graph.vcount()
        
        partitions = la.find_partition(level_graph, la.RBConfigurationVertexPartition, resolution_parameter=compute_resolution_param(node_count), weights="weight")
        if not partitions or len(partitions) == node_count:
            return False
          
        partition_tasks = []
        for partition in partitions:
            entity_ids = [index_to_entity_id_map[index] for index in partition]
            partition_tasks.append(asyncio.create_task(self.parse_partition(entity_ids, level)))
        
        created_communities = cast(list[Entity], await asyncio.gather(*partition_tasks))

        tasks = []
        for community in created_communities:
            tasks.append(asyncio.create_task(community.generate_references()))
        
        references = await asyncio.gather(*tasks)
        flattened_references = [
            reference 
            for entity_references in references 
            for reference in entity_references
        ]
        Reference.objects.bulk_create(flattened_references)

        return True
    
    async def nesting_wise_rollup(self) -> bool:
      # Here, we want to rollup the base level entities into higher level entities
      # and this will be based on the nesting of the entities i.e
      # - classes/methods/variables etc inside classes/functions get collapsed into the containing entity
      # - top level variables get grouped together based on the file they are in and named semantically based on the variables
      all_file_paths = Entity.objects.filter(project=self, level=0).values_list('file_path', flat=True).distinct()

      semaphore = asyncio.Semaphore(40)
      semaphored_parse_partition = semaphored_routine(semaphore, self.parse_partition)
      all_tasks = []
      for file_path in all_file_paths:
          top_level_file_entities = Entity.get_top_level_entities_in_file(self, file_path)
          variable_entities = top_level_file_entities.filter(type=Entity.Type.VARIABLE)
          other_entities = top_level_file_entities.exclude(type=Entity.Type.VARIABLE)

          if variable_entities.exists():
              variable_entity_ids = list(variable_entities.values_list('id', flat=True))
              all_tasks.append(asyncio.create_task(semaphored_parse_partition(variable_entity_ids, 0)))
          
          for parent_entity in other_entities:
              all_children = parent_entity.all_nested_entities
              top_level_children = parent_entity.top_level_nested_entities
              entitiy_ids = [parent_entity.id] + list(top_level_children.values_list('id', flat=True))
              community_entity_ids = [parent_entity.id] + list(all_children.values_list('id', flat=True))
              all_tasks.append(asyncio.create_task(semaphored_parse_partition(entitiy_ids, 0, child_entities_override=community_entity_ids)))

      created_communities = cast(list[Entity], await asyncio.gather(*all_tasks))
      reference_tasks = []
      for community in created_communities:
          semaphored_generate_references = semaphored_routine(semaphore, community.generate_references)
          reference_tasks.append(asyncio.create_task(semaphored_generate_references()))
      
      references = await asyncio.gather(*reference_tasks)
      flattened_references = [
          reference 
          for entity_references in references 
          for reference in entity_references
      ]
      Reference.objects.bulk_create(flattened_references)

      return True

    async def rollup_graph(self, level: int) -> bool:
        if level == 0:
            return await self.nesting_wise_rollup()
        
        return await self.partition_wise_rollup(level)
    
    def __str__(self):
        return self.name


class ProjectVisibility(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="visibilities")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="project_visibilities")

    def __str__(self):
        return f"{self.user.username} can access {self.project.name}"
    
class UserAPIKey(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_key")
    key_hash = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"API Key for {self.user.username}"
    
    @staticmethod
    def generate_key(user):
        """
        Generate a new API key for the user.
        """
        key = hashlib.sha256(os.urandom(32)).hexdigest()
        key_hash = hexify_string(key)
        api_key = UserAPIKey.objects.create(user=user, key_hash=key_hash)
        return api_key, key

class Entity(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="entities")
    name = models.CharField(max_length=255)
    description = models.TextField()
    description_summary = models.TextField(null=True)
    level = models.IntegerField(default=0)

    description_embedding = VectorField(dimensions=settings.EMBEDDING_VECTOR_SIZE, blank=True, null=True)
    description_summary_embedding = VectorField(dimensions=settings.EMBEDDING_VECTOR_SIZE, blank=True, null=True)

    # Level 0 entities are the ones that are directly parsed from the codebase
    # Level 0 properties
    file_path = models.CharField(max_length=4096, null=True)
    start_line = models.IntegerField(null=True)
    end_line = models.IntegerField(null=True)
    start_col = models.IntegerField(null=True)
    content_hash = models.CharField(max_length=64, null=True)
    
    # Higher order entity properties
    # Consider switching to modelling this as a parent_entity relationship
    child_entities = models.ManyToManyField('self', symmetrical=False, related_name='parent_entities')

    class Meta:
        verbose_name_plural = "Entities"

    class Type(models.TextChoices):
        FUNCTION = "function"
        CLASS = "class"
        VARIABLE = "variable"
        INTERFACE = "interface"
        HIGHER_LEVEL_ENTITY = "higher_level_entity"

    type = models.CharField(max_length=20, choices=Type.choices)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.type}: {self.name} ({self.file_path}:{self.start_line}-{self.end_line})" if self.level == 0 else f"{self.type}: {self.name}"
    
    @property
    def summary(self):
        return f"{self.type}: {self.name}\n{self.description}"
    
    @property
    def full_path(self):
        return os.path.join(self.project.root_dir, self.file_path)
    
    @property
    def all_nested_entities(self):
        return Entity.objects.filter(
            project=self.project,
            file_path=self.file_path,
            start_line__gt=self.start_line,
            end_line__lte=self.end_line,
        ).order_by("start_line")
    
    @property
    def top_level_nested_entities(self):
        nested_subquery = Entity.objects.filter(
            project=self.project,
            file_path=self.file_path,
            start_line__lt=OuterRef('start_line'),
            end_line__gte=OuterRef('end_line'),
            start_line__gt=self.start_line,
            end_line__lte=self.end_line,
        )

        top_level_nested_entities = Entity.objects.filter(
            project=self.project,
            file_path=self.file_path,
            start_line__gt=self.start_line,
            end_line__lte=self.end_line,
        ).annotate(
            is_nested=Exists(nested_subquery)
        ).filter(
            is_nested=False
        ).order_by("start_line")

        return top_level_nested_entities
    
    @staticmethod
    def get_top_level_entities_in_file(project: Project, file_path: str) -> QuerySet['Entity']:
        file_entities = Entity.objects.filter(
            project=project,
            file_path=file_path
        )

        nested_subquery = file_entities.filter(
            start_line__lt=OuterRef('start_line'),
            end_line__gte=OuterRef('end_line'),
        )

        top_level_entities_in_file = file_entities.annotate(
            is_nested=Exists(nested_subquery)
        ).filter(
            is_nested=False
        ).order_by("start_line")

        return top_level_entities_in_file

    @staticmethod
    async def generate_entities_at_file_path(project, relative_file_path) -> List['Entity']:
        """
        Generate entities for a given file path.
        """
        file_path = os.path.join(project.root_dir, relative_file_path)
        parser = DynamicParserSelector.select_parser(file_path)
        if not parser:
            print(f"Parser not found for file: {file_path}")
            return

        async def process_entity_type(parse_func):
            entities = await parse_func()
            tasks = []
            async def parse_entity(entity):
                entity['content_hash'] = hashlib.sha256(entity['definition'].encode()).hexdigest()
                entity['description_summary'] = await LLM.summarise_entity_description(entity['full_description'])
                return entity
            
            tasks = [asyncio.create_task(parse_entity(entity)) for entity in entities]
            return await asyncio.gather(*tasks)
        
        async with asyncio.TaskGroup() as tg:
            func_task = tg.create_task(process_entity_type(parser.get_functions))
            class_task = tg.create_task(process_entity_type(parser.get_classes))
            top_level_variable_task = tg.create_task(process_entity_type(parser.get_top_level_variables))
            interface_task = tg.create_task(process_entity_type(parser.get_interfaces))

        function_entities = await func_task
        class_entities = await class_task
        top_level_variable_entities = await top_level_variable_task
        interface_entities = await interface_task

        functions = [Entity(
            project=project,
            name=function['name'],
            description=function['full_description'],
            description_summary=function['description_summary'],
            file_path=relative_file_path,
            start_line=function['start_line'],
            end_line=function['end_line'],
            start_col=function['start_col'],
            content_hash=function['content_hash'],
            type=Entity.Type.FUNCTION
        ) for function in function_entities]

        classes = [Entity(
            project=project,
            name=class_data['name'],
            description=class_data['full_description'],
            description_summary=class_data['description_summary'],
            file_path=relative_file_path,
            start_line=class_data['start_line'],
            end_line=class_data['end_line'],
            start_col=class_data['start_col'],
            content_hash=class_data['content_hash'],
            type=Entity.Type.CLASS
        ) for class_data in class_entities]

        variables = [Entity(
            project=project,
            name=variable['name'],
            description=variable['full_description'],
            description_summary=variable['description_summary'],
            file_path=relative_file_path,
            start_line=variable['start_line'],
            end_line=variable['end_line'],
            start_col=variable['start_col'],
            content_hash=variable['content_hash'],
            type=Entity.Type.VARIABLE
        ) for variable in top_level_variable_entities]

        interfaces = [Entity(
            project=project,
            name=interface['name'],
            description=interface['full_description'],
            description_summary=interface['description_summary'],
            file_path=relative_file_path,
            start_line=interface['start_line'],
            end_line=interface['end_line'],
            start_col=interface['start_col'],
            content_hash=interface['content_hash'],
            type=Entity.Type.INTERFACE
        ) for interface in interface_entities]
        
        data = []
        data.extend(functions)
        data.extend(classes)
        data.extend(variables)
        data.extend(interfaces)

        return data

    async def generate_references_for_higher_level_entity(self) -> List['Reference']:
        # TODO: Optimize this method
        assert self.type == Entity.Type.HIGHER_LEVEL_ENTITY
        other_entities = Entity.objects.filter(project=self.project, level=self.level).exclude(id=self.id)
        references_out = Reference.objects.filter(from_entity__in=self.child_entities.all())
        entities_referenced = references_out.values_list('to_entity', flat=True).distinct()
        other_entities_with_references = other_entities.filter(child_entities__in=entities_referenced)

        async def process_reference(other_entity, reference_list):
            serialized_reference_list = [
                {
                    'from_entity': reference.from_entity.name,
                    'to_entity': reference.to_entity.name,
                    'description': reference.description
                } for reference in reference_list
            ]
            summarised_reference = await LLM.summarise_reference_list_between_concepts(
                {'name': self.name, 'description': self.description},
                {'name': other_entity.name, 'description': other_entity.description}, 
                serialized_reference_list
            )
            return (other_entity, summarised_reference, sum([reference.weight for reference in reference_list]))

        tasks = []
        for other_entity in other_entities_with_references:
            reference_list = Reference.objects.filter(from_entity__in=self.child_entities.all(), to_entity__in=other_entity.child_entities.all())
            if not reference_list:
                continue
            tasks.append(asyncio.create_task(process_reference(other_entity, reference_list)))
        
        results = await asyncio.gather(*tasks)
        references = []
        for other_entity, summarised_reference, weight in results:
            references.append(Reference(
                from_entity=self,
                to_entity=other_entity,
                type=ReferenceTypeChoices.ENTITY_REFERENCE,
                description=summarised_reference,
                weight=weight
            ))
        
        return references
    
    async def generate_references(self, entity_by_path_and_line: Dict[Tuple[str, int], 'Entity']=None, reference_finder=None) -> List['Reference']:
        """
        Generate references for this entity.
        """
        if self.type == Entity.Type.HIGHER_LEVEL_ENTITY:
            return await self.generate_references_for_higher_level_entity()
        else:
            assert reference_finder
            assert entity_by_path_and_line
            return await self.generate_external_references(reference_finder, entity_by_path_and_line)

    async def generate_nested_entity_references(self) -> List['Reference']:
        tasks = []
        nested_tasks = []

        self_parser = DynamicParserSelector.select_parser(self.full_path)

        async def process_reference(from_entity: Entity, to_entity: Entity):
            # TODO: Figure out how to get the right reference type
            data = {
                "source_name": from_entity.name,
                "source_type": from_entity.type,
                "source_summary": from_entity.description_summary,
                "source_definition": self_parser.get_lines(from_entity.start_line, from_entity.end_line),
                "referenced_entity_name": to_entity.name,
                "referenced_entity_type": to_entity.type,
                "referenced_entity_summary": to_entity.description_summary,
                "reference_type": ReferenceTypeChoices.NESTED_ENTITY,
            }
            description = await LLM.summarise_reference_to_other_concept(data)
            return (from_entity, to_entity, ReferenceTypeChoices.NESTED_ENTITY, description)

        for nested_entity in self.top_level_nested_entities:
            nested_tasks.append(asyncio.create_task(nested_entity.generate_nested_entity_references()))
            tasks.append(asyncio.create_task(process_reference(nested_entity, self)))

        nested_results = asyncio.gather(*nested_tasks)
        results = await asyncio.gather(*tasks)

        references = []
        for from_entity, to_entity, reference_type, description in results:
            references.append(Reference(
                from_entity=from_entity,
                to_entity=to_entity,
                type=reference_type,
                description=description,
            ))
        
        nested_references = await nested_results
        flattened_nested_references = [
            reference 
            for nested_references in nested_references 
            for reference in nested_references
        ]
        return references + flattened_nested_references
    
    async def generate_external_references(self, reference_finder: ReferenceFinder, entity_map: Dict[Tuple[str, int], 'Entity']) -> List['Reference']:
        nested_entity_references_tasks = []
        for nested_entity in self.top_level_nested_entities:
            nested_entity_references_tasks.append(asyncio.create_task(nested_entity.generate_external_references(reference_finder, entity_map)))
        
        nested_entity_references = await asyncio.gather(*nested_entity_references_tasks)
        flattened_nested_entity_references = [
            reference 
            for nested_references in nested_entity_references 
            for reference in nested_references
        ]
        nested_references = await self.generate_nested_entity_references()

        parsers: Dict[str, TreeSitterParser] = { self.full_path: DynamicParserSelector.select_parser(self.full_path) }
        self_parser = parsers[self.full_path]
        raw_references = await self_parser.find_references(reference_finder, self.name, self.type, self.start_line-1, self.start_col-1, self.file_path, self.project.root_dir)
        async def process_reference(from_entity, to_entity, reference_type, data):
            description = await LLM.summarise_reference_to_other_concept(data)
            return (from_entity, to_entity, reference_type, description)
        
        tasks = []

        for raw_reference in raw_references:
            reference_type = raw_reference["reference_type"]
            definition_line_number = raw_reference["definition_line_number"]
            definition_rel_path = raw_reference["definition_rel_path"]
            definition_full_path = os.path.join(self.project.root_dir, definition_rel_path)
            referencing_entity = entity_map.get((definition_rel_path, definition_line_number))
            if not referencing_entity:
                continue

            definition_file_parser = parsers.get(definition_rel_path, DynamicParserSelector.select_parser(definition_full_path))
            parsers[definition_rel_path] = definition_file_parser

            data = {
                "source_name": referencing_entity.name,
                "source_type": referencing_entity.type,
                "source_summary": referencing_entity.description_summary,
                "source_definition": definition_file_parser.get_lines(definition_line_number, definition_line_number),
                "referenced_entity_name": self.name,
                "referenced_entity_type": self.type,
                "referenced_entity_summary": self.description_summary,
                "reference_type": reference_type,
            }
            tasks.append(asyncio.create_task(process_reference(referencing_entity, self, reference_type, data)))
        
        results = await asyncio.gather(*tasks)
        references = []

        for from_entity, to_entity, reference_type, description in results:
            references.append(Reference(
                from_entity=from_entity,
                to_entity=to_entity,
                type=reference_type,
                description=description,
            ))
        
        return references + nested_references + flattened_nested_entity_references
    
    @classmethod
    async def batch_set_embedding_vectors(cls, entity_ids: List[int]) -> None:
        # TODO: Optimize this method
        batch_size = 300
        entities = Entity.objects.filter(id__in=entity_ids).exclude(Q(description='') | Q(description_summary='') | Q(description_summary=None))
        async for i in asyncify_iter(range(0, len(entities), batch_size)):
            batch = entities[i:i+batch_size]
            embeddings = await LLM.aget_embedding_vectors([entity.description for entity in batch])
            for entity, embedding in zip(batch, embeddings):
                entity.description_embedding = embedding
                entity.save()
            
            embeddings = await LLM.aget_embedding_vectors([entity.description_summary for entity in batch])
            for entity, embedding in zip(batch, embeddings):
                entity.description_summary_embedding = embedding
                entity.save()

class Reference(models.Model):
    # TODO: Add constraint to ensure that from_entity and to_entity are not the same
    # And that both entities are from the same project
    from_entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="references")
    to_entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="referenced_by")
    
    description = models.TextField()
    description_embedding = VectorField(dimensions=settings.EMBEDDING_VECTOR_SIZE, blank=True, null=True)

    # This is nullable because of higher level entities
    file_path = models.CharField(max_length=4096, null=True)
    start_line = models.IntegerField(null=True)

    weight = models.IntegerField(default=1)
    
    # We intentionally omit ENTITY_REFERENCE from the WEIGHT_MAP
    # because we want to give it a sum of the aggregated weights
    WEIGHT_MAP = {
        ReferenceTypeChoices.NESTED_ENTITY: 5,
        ReferenceTypeChoices.CLASS_VARIABLE: 5,
        ReferenceTypeChoices.CLASS_INHERITANCE: 2,
        ReferenceTypeChoices.DIRECT_REFERENCE: 1
    }

    type = models.CharField(max_length=40, choices=ReferenceTypeChoices.choices)
    metadata = models.JSONField(null=True)

    def __str__(self):
        return f"{self.from_entity.name} references {self.to_entity.name}"
    
    def save(self, *args, **kwargs):
        self.weight = self.WEIGHT_MAP.get(self.type, 1)
        super().save(*args, **kwargs)

    @classmethod
    async def batch_set_embedding_vectors(cls, reference_ids: List[int]) -> None:
        batch_size = 300
        references = Reference.objects.filter(id__in=reference_ids)
        for i in range(0, len(references), batch_size):
            batch = references[i:i+batch_size]
            embeddings = await LLM.aget_embedding_vectors([reference.description for reference in batch])
            for reference, embedding in zip(batch, embeddings):
                reference.description_embedding = embedding
                reference.save()

class Conversation(models.Model):
    project_visibility = models.ForeignKey(ProjectVisibility, on_delete=models.CASCADE, related_name="conversations")
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def recent_turns(self):
        return self.turns.order_by("created_at")[:5]
    
    @property
    def serialized_recent_turns(self):
        return [
            {
                "role": turn.role,
                "content": turn.content,
            }
            for turn in self.recent_turns
        ]

    def add_turn(self, role: 'ConversationTurn.ConversationRole', content: str):
        """
        Add a new turn to the conversation.
        """
        turn = ConversationTurn(conversation=self, role=role, content=content)
        turn.save()
        return turn

class ConversationTurn(models.Model):
    class ConversationRole(models.TextChoices):
        USER = "user"
        ASSISTANT = "assistant"

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="turns")
    role = models.CharField(max_length=255, choices=ConversationRole.choices)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.role}: {self.content}"
  