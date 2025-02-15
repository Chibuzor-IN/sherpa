import asyncio
import time
import igraph
from indexer.constants import ReferenceTypeChoices
import leidenalg as la
import os

from typing import List, cast

from django.conf import settings
from django.db import models
from django.db.models import Q, OuterRef

from indexer.llm import LLM
from indexer.parser import PythonParser
from indexer.utils import asyncify_iter, compute_resolution_param

from pgvector.django import VectorField # type: ignore

class Project(models.Model):
    name = models.CharField(max_length=255)
    root_dir = models.CharField(max_length=4096)
    
    async def parse_project(self):
        """
        Parse the project and generate entities.
        """
        # time the parsing process
        start_time = time.perf_counter()
        await self.parse_folder('')
        print('PARSED FOLDERS AND FILES IN:', time.perf_counter() - start_time)
        await self.generate_references()
        print('GENERATED REFERENCES IN:', time.perf_counter() - start_time)
        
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

    async def parse_folder(self, folder_path):
        """
        Parse a folder and generate entities.
        """
        full_path = os.path.join(self.root_dir, folder_path)
        ignore_list = ["__pycache__", ".git", "migrations", "env", "sample_projects"]
        dir_items = [item for item in os.listdir(full_path) if item not in ignore_list]

        tasks = []
        for item in dir_items:
            item_path = os.path.join(full_path, item)
            if os.path.isdir(item_path):
                tasks.append(asyncio.create_task(self.parse_folder(item_path)))
            elif item.endswith(".py"):
                relative_path = os.path.relpath(item_path, self.root_dir)
                tasks.append(asyncio.create_task(Entity.generate_entities_at_file_path(self, relative_path)))
        
        await asyncio.gather(*tasks)

    async def generate_references(self):
      entities = Entity.objects.filter(project=self)
      tasks = []
      for entity in entities:
          tasks.append(asyncio.create_task(entity.generate_references()))
      
      await asyncio.gather(*tasks)

    def resolve_class_entity(self, class_name, relative_file_path):
        # TODO: We should check if the user imported the class under an alias
        # i.e from library_system import Person as P
        # In this case, we should return the entity for Person, not for P

        entity_in_same_file_exists = Entity.objects.filter(project=self, type=Entity.Type.CLASS, name=class_name, file_path=relative_file_path).exists()
        if entity_in_same_file_exists:
            return Entity.objects.get(project=self, type=Entity.Type.CLASS, name=class_name, file_path=relative_file_path)

        # If the entity is not in the same file, search the whole project
        # We have to take into account that there might be multiple entities with the same name
        # So we have to get all the candidates and then filter by which one has an import path
        # from the class definition to the file_path
        # For now we'd just assume that the class is imported directly from the containing file
        # TODO: Add support for resolving the full import graph
        full_path = os.path.join(self.root_dir, relative_file_path)
        parser = PythonParser(full_path)
        resolved_import = parser.resolve_import_origin(class_name)
        if not resolved_import:
            return None
        
        module_path, actual_class_name = resolved_import
        split_file_path = full_path.split("/")
        split_module_path = module_path.split(".")
        is_relative_import = module_path.startswith(".")
        if is_relative_import:
            split_module_path.pop(0)
            while split_module_path[0] == '':
                split_module_path.pop(0)
                split_file_path.pop()
            
            import_path = '/'.join(split_file_path + split_module_path)
        else:
            import_path = module_path.replace(".", "/")
            import_path = os.path.join(self.root_dir, import_path)

        candidate = Entity.objects.filter(project=self, type=Entity.Type.CLASS, name=actual_class_name, file_path=import_path).first()
        return candidate    

    def resolve_entity(self, entity_name, relative_file_path, parent_entity_name=None) -> 'Entity':
        # TODO: We should check if the user imported the class under an alias
        # i.e from library_system import Person as P
        # In this case, we should return the entity for Person, not for P
        parent_entity = None
        if parent_entity_name:
            parent_entity = self.resolve_class_entity(parent_entity_name, relative_file_path)
            if not parent_entity:
                return None

        same_file_entity = Entity.objects.filter(project=self, name=entity_name, file_path=relative_file_path)
        if same_file_entity:
            return same_file_entity.get()

        # If the entity is not in the same file, search the whole project
        # We have to take into account that there might be multiple entities with the same name
        # So we have to get all the candidates and then filter by which one has an import path
        # from the class definition to the file_path
        # For now we'd just assume that the class is imported directly from the containing file
        # TODO: Add support for resolving the full import graph
        full_path = os.path.join(self.root_dir, relative_file_path)
        parser = PythonParser(full_path)
        resolved_import = parser.resolve_import_origin(entity_name)
        if not resolved_import:
            return None
        
        module_path, actual_class_name = resolved_import
        split_file_path = full_path.split("/")
        split_module_path = module_path.split(".")
        is_relative_import = module_path.startswith(".")
        if is_relative_import:
            split_module_path.pop(0)
            while split_module_path[0] == '':
                split_module_path.pop(0)
                split_file_path.pop()
            
            import_path = '/'.join(split_file_path + split_module_path)
        else:
            import_path = module_path.replace(".", "/")
            import_path = os.path.join(self.root_dir, import_path)

        if parent_entity:
            candidate = Entity.objects.filter(
                project=self, 
                name=actual_class_name, 
                file_path=import_path, 
                start_line__gt=parent_entity.start_line,
                end_line__lte=parent_entity.end_line
            ).first()
        else:
            candidate = Entity.objects.filter(project=self, name=actual_class_name, file_path=import_path).first()
        return candidate    

    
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

    async def rollup_graph(self, level: int) -> bool:
        # To rollup a graph, we need to detect communities in the graph
        # and then create a new entity for each community
        # by combining the entities in the community

        level_data = self.level_to_graph(level)
        level_graph = level_data['graph']
        index_to_entity_id_map = level_data['index_to_entity_id_map']
        new_level = level + 1

        node_count = level_graph.vcount()
        
        partitions = la.find_partition(level_graph, la.RBConfigurationVertexPartition, resolution_parameter=compute_resolution_param(node_count), weights="weight")
        if not partitions or len(partitions) == node_count:
            return False
        
        async def parse_partition(partition) -> Entity:
            entity_ids = [index_to_entity_id_map[index] for index in partition]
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
            community, _ = Entity.objects.get_or_create(
                project=self,
                name=community_name,
                description=community_description,
                description_summary=await LLM.summarise_entity_description(community_description),
                level=new_level,
                type=Entity.Type.HIGHER_LEVEL_ENTITY
            )
            community.child_entities.set(partition_entities)
            return community
            
        partition_tasks = []
        for partition in partitions:
            partition_tasks.append(asyncio.create_task(parse_partition(partition)))
        
        created_communities = cast(list[Entity], await asyncio.gather(*partition_tasks))

        tasks = []
        for community in created_communities:
            tasks.append(asyncio.create_task(community.generate_references()))
        
        await asyncio.gather(*tasks)

        return True
    
    def __str__(self):
        return self.name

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
    content_hash = models.CharField(max_length=64, null=True)
    
    # Higher order entity properties
    child_entities = models.ManyToManyField('self', symmetrical=False, related_name='parent_entities')

    class Meta:
        verbose_name_plural = "Entities"

    class Type(models.TextChoices):
        FUNCTION = "function"
        CLASS = "class"
        VARIABLE = "variable"
        IMPORT_BLOCK = "import_block"
        CODE_BLOCK = "code_block"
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
    
    @staticmethod
    async def generate_entities_at_file_path(project, relative_file_path):
        """
        Generate entities for a given file path.
        """
        file_path = os.path.join(project.root_dir, relative_file_path)
        parser = PythonParser(file_path)

        async def process_entity_type(parse_func):
            entities = await parse_func()
            tasks = []
            async def parse_entity(entity):
                entity['content_hash'] = hash(entity['definition'])
                entity['description_summary'] = await LLM.summarise_entity_description(entity['full_description'])
                return entity
            
            tasks = [asyncio.create_task(parse_entity(entity)) for entity in entities]
            return await asyncio.gather(*tasks)
        
        start_time = time.perf_counter()
        print(f"Parsing {file_path}")
        async with asyncio.TaskGroup() as tg:
            func_task = tg.create_task(process_entity_type(parser.get_functions))
            class_task = tg.create_task(process_entity_type(parser.get_classes))
        function_entities = await func_task
        class_entities = await class_task
        print('Extracted entities in:', time.perf_counter() - start_time)

        functions = [Entity(
            project=project,
            name=function['name'],
            description=function['full_description'],
            description_summary=function['description_summary'],
            file_path=relative_file_path,
            start_line=function['start_line'],
            end_line=function['end_line'],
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
            content_hash=class_data['content_hash'],
            type=Entity.Type.CLASS
        ) for class_data in class_entities]
        print('Created entities in:', time.perf_counter() - start_time)
        
        data = []
        data.extend(functions)
        data.extend(classes)

        Entity.objects.bulk_create(data)

    async def generate_references_for_higher_level_entity(self):
        # TODO: Optimize this method
        assert self.type == Entity.Type.HIGHER_LEVEL_ENTITY
        other_entities = Entity.objects.filter(project=self.project, level=self.level).exclude(id=self.id)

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
        for other_entity in other_entities:
            reference_list = Reference.objects.filter(from_entity__in=self.child_entities.all(), to_entity__in=other_entity.child_entities.all())
            if not reference_list:
                continue
            tasks.append(asyncio.create_task(process_reference(other_entity, reference_list)))
        
        results = await asyncio.gather(*tasks)
        for other_entity, summarised_reference, weight in results:
            Reference.objects.update_or_create(from_entity=self, to_entity=other_entity, type=ReferenceTypeChoices.ENTITY_REFERENCE, defaults={"description": summarised_reference, "weight": weight})
    
    async def generate_references(self):
        """
        Generate references for this entity.
        """
        if self.type == Entity.Type.HIGHER_LEVEL_ENTITY:
            await self.generate_references_for_higher_level_entity()
        else:
            await self.generate_dependencies()

    async def generate_nested_entity_references(self):
        top_level_nested_entities = Entity.objects.filter(
            project=self.project,
            file_path=self.file_path,
            start_line__gt=self.start_line,
            end_line__lte=self.end_line
        ).exclude(
            # Exclude entities that are nested within another entity at the same level
            start_line__gt=OuterRef("start_line"),
            end_line__lte=OuterRef("end_line")
        ).order_by("start_line")
        tasks = []
        nested_tasks = []

        async def process_reference(from_entity, to_entity):
            # TODO: Figure out how to get the right reference type
            data = {
                "source_name": from_entity.name,
                "source_type": from_entity.type,
                "reference_type": ReferenceTypeChoices.NESTED_ENTITY,
                "source_summary": from_entity.description_summary,
                "reference_name": to_entity.name,
                "referenced_entity_summary": to_entity.description_summary,
            }
            description = await LLM.summarise_reference_to_other_concept(data)
            return (from_entity, to_entity, ReferenceTypeChoices.NESTED_ENTITY, description)

        for nested_entity in top_level_nested_entities:
            nested_tasks.append(asyncio.create_task(nested_entity.generate_nested_entity_references()))
            tasks.append(asyncio.create_task(process_reference(nested_entity, self)))

        nested_results = asyncio.gather(*nested_tasks)
        results = await asyncio.gather(*tasks)
        for from_entity, to_entity, reference_type, description in results:
            Reference.objects.update_or_create(
                from_entity=from_entity,
                to_entity=to_entity,
                type=reference_type,
                defaults={"description": description}
            )
        
        await nested_results
    
    async def generate_dependencies(self):
        """Extracts dependencies for an entity."""
        parser = PythonParser(self.file_path)
        exclude_lines = set()
        tasks = []

        await self.generate_nested_entity_references()

        all_nested_entities = Entity.objects.filter(
            project=self.project,
            file_path=self.file_path,
            start_line__gt=self.start_line,
            end_line__lte=self.end_line
        )
        for nested_entity in all_nested_entities:
            exclude_lines.update(range(nested_entity.start_line, nested_entity.end_line + 1))

        async def process_reference(from_entity, to_entity, reference_type, data):
            description = await LLM.summarise_reference_to_other_concept(data)
            return (from_entity, to_entity, reference_type, description)

        dependencies = parser.extract_dependencies(self.start_line, self.end_line, exclude_lines)
        for dep in dependencies:
            referenced_entity_name = dep["referenced_entity"]
            reference_type = dep["reference_type"]
            parent_entity_name = dep.get("parent_entity")
            referenced_entity = self.project.resolve_entity(referenced_entity_name, self.file_path, parent_entity_name=parent_entity_name)
            if referenced_entity:
                data = {
                    "source_name": self.name,
                    "source_type": self.type,
                    "reference_type": reference_type,
                    "source_summary": self.summary,
                    "reference_name": referenced_entity.name,
                    "referenced_entity_summary": referenced_entity.summary,
                }
                tasks.append(asyncio.create_task(process_reference(self, referenced_entity, reference_type, data)))

        results = await asyncio.gather(*tasks)
        for from_entity, to_entity, reference_type, description in results:
            Reference.objects.update_or_create(
                from_entity=from_entity,
                to_entity=to_entity,
                type=reference_type,
                defaults={"description": description}
            )

    @classmethod
    async def batch_set_embedding_vectors(cls, entity_ids: List[int]) -> None:
        # TODO: Optimize this method
        batch_size = 600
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

    weight = models.IntegerField(default=1)
    
    # We intentionally omit ENTITY_REFERENCE from the WEIGHT_MAP
    # because we want to give it a sum of the aggregated weights
    WEIGHT_MAP = {
        ReferenceTypeChoices.CLASS_METHOD: 2,
        ReferenceTypeChoices.CLASS_VARIABLE: 2,
        ReferenceTypeChoices.CLASS_INHERITANCE: 2,
        ReferenceTypeChoices.FUNCTION_PARAM: 1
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
        batch_size = 600
        references = Reference.objects.filter(id__in=reference_ids)
        for i in range(0, len(references), batch_size):
            batch = references[i:i+batch_size]
            embeddings = await LLM.aget_embedding_vectors([reference.description for reference in batch])
            for reference, embedding in zip(batch, embeddings):
                reference.description_embedding = embedding
                reference.save()
