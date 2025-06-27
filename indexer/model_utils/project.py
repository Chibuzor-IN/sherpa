import hashlib
import os
from typing import Dict, List, Tuple 

from indexer.models import Project, Entity, FileMetadata

class ProjectUtil:
    async def incremental_index(self, project: Project):
        # Here, we want to get the index diff for the project in terms of:
        # - New files added
        # - Existing files deleted
        # - New entities added within existing files
        # - Existing entities updated
        # - Existing entities deleted
        project.init_reference_finder()
        project_root = project.root_dir
        existing_files_by_path = {file.file_path: file for file in FileMetadata.objects.filter(project=project)}

        new_files = []
        deleted_files = set(existing_files_by_path.keys())
        updated_files: List[FileMetadata] = []

        def traverse_directory(root_dir):
            for root, directories, files in os.walk(root_dir):
                for file_name in files:
                    if file_name in project.ignore_list:
                        continue
                    full_path = os.path.join(root, file_name)
                    rel_path = os.path.relpath(full_path, project_root)
                    if rel_path not in existing_files_by_path:
                        new_files.append(rel_path)
                    else:
                        existing_file = existing_files_by_path[rel_path]
                        current_file_hash = hashlib.sha256(open(full_path, 'rb').read()).hexdigest()
                        if existing_file.content_hash != current_file_hash:
                            updated_files.append(existing_file)
                        deleted_files.remove(rel_path)

                for directory in directories:
                    if directory in project.ignore_list:
                        continue
                    full_dir_path = os.path.join(root, directory)
                    traverse_directory(full_dir_path)
        
        # Index new files
        new_entities: List[Entity] = []
        for file_path in new_files:
            file_entities = Entity.generate_entities_at_file_path(self, file_path)
            new_entities.extend(file_entities)

        # Index updated files
        # Hard updated entities are those that actually have a change in content
        # Soft updated entities are those that have a change in start/end positions but not content
        hard_updated_entities: List[Entity] = []
        soft_updated_entities: List[Entity] = []
        deleted_entitiy_ids = set()

        project_entities = Entity.objects.filter(project=project)
        existing_entities_by_path_and_name: Dict[Tuple[str, str], Entity] = {}
        entities_by_file_path: Dict[str, List[Entity]] = {}

        for entity in project_entities:
            if entity.file_path not in entities_by_file_path:
                entities_by_file_path[entity.file_path] = []
            entities_by_file_path[entity.file_path].append(entity)
            existing_entities_by_path_and_name[(entity.file_path, entity.name)] = entity

        for file in updated_files:
            file_path = file.file_path
            file_entities = Entity.generate_entities_at_file_path(self, file_path)
            deleted_file_entity_ids = set([entity.pk for entity in entities_by_file_path.get(file_path, [])])
            for entity in file_entities:
                if (entity.file_path, entity.name) in existing_entities_by_path_and_name:
                    existing_entity = existing_entities_by_path_and_name[(entity.file_path, entity.name)]
                    if existing_entity.content_hash == entity.content_hash:
                        deleted_file_entity_ids.discard(existing_entity.pk)
                        if existing_entity.start_line != entity.start_line or existing_entity.end_line != entity.end_line:
                            # Soft update: only start/end lines changed, not content
                            entity.pk = existing_entity.pk
                            soft_updated_entities.append(entity)
                        continue
                    entity.pk = existing_entity.pk
                    entity.description = None
                    entity.description_summary = None
                    entity.description_embedding = None
                    entity.description_summary_embedding = None
                    hard_updated_entities.append(entity)
                else:  
                    new_entities.append(entity)
            
            deleted_entitiy_ids.update(deleted_file_entity_ids)
        
        if soft_updated_entities:
            Entity.objects.bulk_update(soft_updated_entities, ['start_line', 'end_line'])
        
        if hard_updated_entities:
            Entity.objects.bulk_update(hard_updated_entities, ['start_line', 'end_line', 'content_hash', 'description', 'description_summary', 'description_embedding', 'description_summary_embedding'])

        created_entities = Entity.objects.bulk_create(new_entities)
        await project.generate_references(created_entities)

        # Clear out deleted files
        deleted_file_metadata = FileMetadata.objects.filter(project=project, file_path__in=deleted_files)
        deleted_file_metadata.delete()

        deleted_entities = Entity.objects.filter(project=project, file_path__in=deleted_files).union(Entity.objects.filter(project=project, pk__in=list(deleted_entitiy_ids)))
        deleted_entities.delete()

        FileMetadata.generate_metadata_for_project(project)
        await project.summarise_level_zero_entities()


    
