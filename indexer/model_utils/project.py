import asyncio
import hashlib
import os
from typing import Dict, List, Tuple

from django.db.models import Q

from indexer.models import Project, Entity, FileMetadata, Reference
from indexer.parser.base import TreeSitterParser
from indexer.parser.selector import DynamicParserSelector


class ProjectUtil:
    @staticmethod
    async def incremental_index(project: Project):
        # Here, we want to get the index diff for the project in terms of:
        # - New files added
        # - Existing files deleted
        # - New entities added within existing files
        # - Existing entities updated
        # - Existing entities deleted
        project.init_reference_finder()
        project_root = project.root_dir
        existing_files_by_path = {
            file.file_path: file
            for file in FileMetadata.objects.filter(project=project)
        }

        new_files = []
        deleted_files = set(existing_files_by_path.keys())
        updated_files: List[FileMetadata] = []

        for root, directories, files in os.walk(project_root):
            directories[:] = [d for d in directories if d not in project.ignore_list]
            print(
                "Walking through directory:",
                root,
                "with directories:",
                directories,
                "and files:",
                files,
            )
            for file_name in files:
                if file_name in project.ignore_list:
                    print(f"Ignoring file: {file_name} in {root}")
                    continue
                full_path = os.path.join(root, file_name)
                parser = DynamicParserSelector.select_parser(full_path)
                rel_path = os.path.relpath(full_path, project_root)
                if rel_path not in existing_files_by_path:
                    if not parser:
                        continue
                    new_files.append(rel_path)
                else:
                    existing_file = existing_files_by_path[rel_path]
                    current_file_hash = hashlib.sha256(
                        open(full_path, "rb").read()
                    ).hexdigest()
                    if existing_file.content_hash != current_file_hash:
                        updated_files.append(existing_file)
                    deleted_files.remove(rel_path)

        # Index new files
        new_entities: List[Entity] = []
        for file_path in new_files:
            file_entities = Entity.generate_entities_at_file_path(project, file_path)
            new_entities.extend(file_entities)

        print(
            f"New files: {len(new_files)}, Updated files: {len(updated_files)}, Deleted files: {len(deleted_files)}"
        )
        # Index updated files
        # Hard updated entities are those that actually have a change in content
        # Soft updated entities are those that have a change in start/end positions but not content
        hard_updated_entities: List[Entity] = []
        soft_updated_entities: List[Entity] = []
        deleted_entity_ids = set()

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
            file_entities = Entity.generate_entities_at_file_path(project, file_path)
            deleted_file_entity_ids = set(
                [entity.pk for entity in entities_by_file_path.get(file_path, [])]
            )
            for entity in file_entities:
                if (
                    entity.file_path,
                    entity.name,
                ) in existing_entities_by_path_and_name:
                    existing_entity = existing_entities_by_path_and_name[
                        (entity.file_path, entity.name)
                    ]
                    if existing_entity.content_hash == entity.content_hash:
                        deleted_file_entity_ids.discard(existing_entity.pk)
                        if (
                            existing_entity.start_line != entity.start_line
                            or existing_entity.end_line != entity.end_line
                        ):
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

            deleted_entity_ids.update(deleted_file_entity_ids)

        if soft_updated_entities:
            Entity.objects.bulk_update(
                soft_updated_entities, ["start_line", "end_line"]
            )

        if hard_updated_entities:
            Entity.objects.bulk_update(
                hard_updated_entities,
                [
                    "start_line",
                    "end_line",
                    "content_hash",
                    "description",
                    "description_summary",
                    "description_embedding",
                    "description_summary_embedding",
                ],
            )

        created_entities = Entity.objects.bulk_create(new_entities)

        # Clear out deleted files
        deleted_file_metadata = FileMetadata.objects.filter(
            project=project, file_path__in=deleted_files
        )
        deleted_file_metadata.delete()

        deleted_entities = Entity.objects.filter(
            Q(project=project)
            & (Q(pk__in=list(deleted_entity_ids)) | Q(file_path__in=deleted_files))
        )

        affected_level_zero_entity_ids = {
            entity.pk for entity in hard_updated_entities + list(deleted_entities)
        }
        current_top_level_variable_entities = Entity.get_top_level_entities(
            project
        ).filter(type=Entity.Type.VARIABLE)
        created_variable_entity_files = current_top_level_variable_entities.filter(
            id__in=[
                entity.pk
                for entity in created_entities
                if entity.type == Entity.Type.VARIABLE
            ]
        ).values_list("file_path", flat=True)
        affected_top_level_variable_entity_ids = set(
            current_top_level_variable_entities.filter(
                file_path__in=created_variable_entity_files
            ).values_list("pk", flat=True)
        )

        affected_level_one_entities = Entity.objects.filter(
            project=project,
            level=1,
            child_entities__in=affected_level_zero_entity_ids
            | affected_top_level_variable_entity_ids,
        ).distinct()
        affected_level_one_entities.delete()

        deleted_entities.delete()

        print(
            f"Created entities: {len(created_entities)}, Hard updated entities: {len(hard_updated_entities)}, Soft updated entities: {len(soft_updated_entities)}, Deleted entities: {len(deleted_entities)}"
        )

        FileMetadata.generate_metadata_for_project(project)

        # Of the updated entities, we need to regenerate their references
        project_entities = Entity.objects.filter(project=project)
        entities_by_full_path_and_start_line: Dict[Tuple[str, int], List[Entity]] = {}
        for entity in project_entities:
            if (
                entity.full_path,
                entity.start_line,
            ) not in entities_by_full_path_and_start_line:
                entities_by_full_path_and_start_line[
                    (entity.full_path, entity.start_line)
                ] = []
            entities_by_full_path_and_start_line[
                (entity.full_path, entity.start_line)
            ].append(entity)

        cleared_references = Reference.objects.filter(
            from_entity__in=hard_updated_entities
        )
        cleared_references.delete()

        definition_tasks = []
        parser_map: Dict[str, TreeSitterParser] = {}
        # We want to check for all the referenced entities in
        # the newly added code
        for entity in created_entities + hard_updated_entities:
            parser: TreeSitterParser = parser_map.get(
                entity.file_path, DynamicParserSelector.select_parser(entity.full_path)
            )
            assert parser
            parser_map[entity.file_path] = parser

            definition_tasks.append(
                asyncio.create_task(
                    parser.get_referenced_entities_in_block(
                        project.reference_finder,
                        entity.start_line - 1,
                        entity.end_line - 1,
                    )
                )
            )

        definitions_in_blocks = await asyncio.gather(*definition_tasks)
        reference_update_candidate_entities: List[Entity] = []
        for definitions in definitions_in_blocks:
            for definition in definitions:
                if not definition:
                    continue
                full_path_start_line_pair = (definition[0], definition[1] + 1)
                if full_path_start_line_pair in entities_by_full_path_and_start_line:
                    entities = entities_by_full_path_and_start_line[
                        full_path_start_line_pair
                    ]
                    reference_update_candidate_entities.extend(entities)

        candidate_reference_entities = Entity.objects.filter(
            project=project,
            pk__in=[
                entity.pk
                for entity in reference_update_candidate_entities + created_entities
            ],
        ).distinct()
        await project.generate_references(candidate_reference_entities)
        await project.summarise_level_zero_entities()

        # Reconstruct the higher level entities
        # For now we'd just use a super simple algo and clear all the affected higher level entities
        # and rerun the rollup process
        # TODO: Optimise this later
        gt_level_one_entities = Entity.objects.filter(project=project, level__gt=1)
        gt_level_one_entities.delete()

        untouched_top_level_entities = Entity.get_top_level_entities(project).exclude(
            pk__in=[entity.pk for entity in hard_updated_entities + created_entities]
        )
        untouched_top_level_entities_id_set = set(
            untouched_top_level_entities.values_list("pk", flat=True)
        )

        level = 0
        rolled_up = await project.rollup_graph(
            level, untouched_top_level_entities_id_set
        )
        while rolled_up:
            level += 1
            rolled_up = await project.rollup_graph(level)
