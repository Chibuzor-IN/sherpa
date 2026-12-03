import asyncio
import hashlib
import time
import igraph
import leidenalg as la
import os
import pytz

from collections import Counter
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, cast

from django.utils import timezone
from django.conf import settings
from django.db import models
from django.db.models import Q, OuterRef, Exists, QuerySet

from pgvector.django import VectorField  # type: ignore

from indexer.constants import FILE_NODE_ENTITY_LIMIT, ReferenceTypeChoices
from indexer.llm import LLM
from indexer.parser.base import TreeSitterParser
from indexer.parser.selector import DynamicParserSelector
from indexer.reference_finder import ReferenceFinder
from indexer.utils import (
    asyncify_iter,
    compute_resolution_param,
    hexify_string,
    is_ignored,
    semaphored_routine,
)


def default_ignore_list_callable():
    return ["__pycache__", ".git", "migrations", "env", "node_modules"]


class Project(models.Model):
    name = models.CharField(max_length=255)
    root_dir = models.CharField(max_length=4096)
    ignore_list = models.JSONField(default=default_ignore_list_callable)
    git_origin_digest = models.CharField(max_length=4096, null=True)

    class LanguageTypeChoices(models.TextChoices):
        PYTHON = "py", "Python"
        JAVASCRIPT = "js", "JavaScript"
        TYPESCRIPT = "ts", "TypeScript"
        TSX = "tsx", "TypeScript React"
        JSX = "jsx", "JavaScript React"
        GOLANG = "go", "Go"

    language_type = models.CharField(
        max_length=200,
        choices=LanguageTypeChoices.choices,
        default=LanguageTypeChoices.PYTHON,
    )

    parser_map = dict()
    reference_finder = None

    def init_reference_finder(self):
        """
        Initialize the reference finder for the project.
        """
        self.reference_finder = ReferenceFinder(
            self.name, self.root_dir, self.language_type
        )
        self.dry_parse_folder("")

    async def parse_project(self):
        """
        Parse the project and generate entities.
        """
        self.init_reference_finder()
        # time the parsing process
        start_time = time.perf_counter()
        generated_entities = self.parse_folder("")
        Entity.objects.bulk_create(generated_entities)
        FileMetadata.generate_metadata_for_project(self)
        await self.summarise_level_zero_entities()
        print("PARSED FOLDERS AND FILES IN:", time.perf_counter() - start_time)
        await self.generate_references()
        print("GENERATED REFERENCES IN:", time.perf_counter() - start_time)

        self.reference_finder.cleanup()

        level = 0
        rolled_up = await self.rollup_graph(level)
        while rolled_up:
            level += 1
            rolled_up = await self.rollup_graph(level)
        await self.create_root_node(level)
        print("ROLLED UP GRAPH IN:", time.perf_counter() - start_time)

        project_entity_ids = list(
            Entity.objects.filter(project=self).values_list("id", flat=True)
        )
        project_reference_ids = list(
            Reference.objects.filter(from_entity__project=self).values_list(
                "id", flat=True
            )
        )

        await Entity.batch_set_embedding_vectors(project_entity_ids)
        await Reference.batch_set_embedding_vectors(project_reference_ids)

    async def summarise_level_zero_entities(self):
        level_zero_entities = Entity.objects.filter(project=self, level=0)
        # LLM-bound: match the global LLM concurrency (SHERPA_LLM_CONCURRENCY) so this
        # phase isn't capped below it.
        semaphore = asyncio.Semaphore(LLM.max_concurrent_requests)
        tasks = []
        for entity in level_zero_entities:
            semaphored_generate_descriptions = semaphored_routine(
                semaphore, entity.generate_descriptions
            )
            tasks.append(asyncio.create_task(semaphored_generate_descriptions()))

        updated_entities = await asyncio.gather(*tasks)
        Entity.objects.bulk_update(
            updated_entities, ["description"]
        )

    def _unignored_items(self, folder_full_path: str) -> List[str]:
        return [
            item
            for item in os.listdir(folder_full_path)
            if not is_ignored(
                os.path.relpath(os.path.join(folder_full_path, item), self.root_dir),
                self.ignore_list,
            )
        ]

    def parse_folder(self, folder_path) -> List["Entity"]:
        """
        Parse a folder and generate entities.
        """
        folder_full_path = os.path.join(self.root_dir, folder_path)
        dir_items = self._unignored_items(folder_full_path)

        file_results = []
        folder_results = []

        for item in dir_items:
            item_path = os.path.join(folder_full_path, item)
            if os.path.isdir(item_path):
                folder_results.append(self.parse_folder(item_path))
            elif DynamicParserSelector.is_supported_extension(item_path):
                relative_path = os.path.relpath(item_path, self.root_dir)
                full_path = os.path.join(self.root_dir, relative_path)
                self.reference_finder.index_file(full_path)
                file_results.append(
                    Entity.generate_entities_at_file_path(self, relative_path)
                )

        all_results = folder_results + file_results
        flattened_results = [
            inner_item for outer_item in all_results for inner_item in outer_item
        ]

        return flattened_results

    def dry_parse_folder(self, folder_path):
        """
        Parse a folder and generate entities.
        """
        folder_full_path = os.path.join(self.root_dir, folder_path)
        dir_items = self._unignored_items(folder_full_path)

        for item in dir_items:
            item_path = os.path.join(folder_full_path, item)
            if os.path.isdir(item_path):
                self.dry_parse_folder(item_path)
            elif DynamicParserSelector.is_supported_extension(item_path):
                relative_path = os.path.relpath(item_path, self.root_dir)
                full_path = os.path.join(self.root_dir, relative_path)
                self.reference_finder.index_file(full_path)

    @staticmethod
    def _outermost_entities(entities: Iterable["Entity"]) -> List["Entity"]:
        """
        The entities not nested inside another entity of the same set. Nesting
        follows Entity.all_nested_entities: same file, a later start line and an
        end line no later than the parent's.
        """
        by_file: Dict[Optional[str], List["Entity"]] = {}
        outermost: List["Entity"] = []
        for entity in entities:
            if entity.file_path is None or entity.start_line is None:
                outermost.append(entity)
            else:
                by_file.setdefault(entity.file_path, []).append(entity)

        for file_entities in by_file.values():
            file_entities.sort(key=lambda e: (e.start_line, -e.end_line))
            enclosing: Optional["Entity"] = None
            for entity in file_entities:
                if (
                    enclosing is not None
                    and entity.start_line > enclosing.start_line
                    and entity.end_line <= enclosing.end_line
                ):
                    continue
                enclosing = entity
                outermost.append(entity)
        return outermost

    async def generate_references(self, entity_qs: Optional[Iterable["Entity"]] = None):
        entities = Entity.objects.filter(project=self) if entity_qs is None else entity_qs
        references = Reference.objects.filter(from_entity__project=self)

        entity_by_path_and_line = {
            (entity.file_path, entity.start_line): entity for entity in entities
        }
        reference_map = {
            (
                reference.from_entity.name,
                reference.to_entity.name,
                reference.type,
                reference.start_line,
            ): reference
            for reference in references
        }

        tasks = []
        semaphore = asyncio.Semaphore(200)
        # Entity.generate_external_references recurses into nested entities, so
        # start only from entities that aren't nested inside another one in the
        # set; otherwise every nested entity is processed once per ancestor.
        for entity in self._outermost_entities(entities):
            semaphored_generate_references = semaphored_routine(
                semaphore, entity.generate_references
            )
            task = semaphored_generate_references(
                entity_by_path_and_line=entity_by_path_and_line,
                reference_map=reference_map,
                reference_finder=self.reference_finder,
            )
            tasks.append(asyncio.create_task(task))

        references = await asyncio.gather(*tasks)
        flattened_references = []
        seen_reference_keys = set()
        for entity_references in references:
            for reference in entity_references:
                # Same key as reference_map, which treats these as one reference
                key = (
                    reference.from_entity.pk,
                    reference.to_entity.pk,
                    reference.type,
                    reference.start_line,
                )
                if key in seen_reference_keys:
                    continue
                seen_reference_keys.add(key)
                flattened_references.append(reference)
        created_references = Reference.bulk_create_with_weights(flattened_references)

        tasks = []
        description_semaphore = asyncio.Semaphore(LLM.max_concurrent_requests)
        for reference in created_references:
            if not reference.description:
                semaphored_generate_description = semaphored_routine(
                    description_semaphore, reference.generate_description
                )
                tasks.append(asyncio.create_task(semaphored_generate_description()))

        generated_references = await asyncio.gather(*tasks)
        Reference.objects.bulk_update(generated_references, ["description"])

    def level_to_graph(self, level: int):
        level_graph = igraph.Graph(directed=True)
        entities = list(
            Entity.objects.filter(project=self, level=level)
            .order_by("id")
            .values_list("id", "name")
        )
        entity_ids = [entity_id for entity_id, _ in entities]
        entity_id_to_index_map = {}
        index_to_entity_id_map = {}
        for index, entity_id in enumerate(entity_ids):
            entity_id_to_index_map[entity_id] = index
            index_to_entity_id_map[index] = entity_id

        # Endpoints and weight must come from the same row: reading them in two
        # unordered queries let Postgres return the rows in different orders,
        # which put ~65% of the weights on the wrong edges.
        reference_rows = (
            Reference.objects.filter(
                Q(from_entity__in=entity_ids) | Q(to_entity__in=entity_ids)
            )
            .distinct()
            .values_list("from_entity_id", "to_entity_id", "weight")
        )
        reference_edge_pairs = []
        pair_weights = []
        for from_id, to_id, weight in reference_rows:
            reference_edge_pairs.append(
                (entity_id_to_index_map[from_id], entity_id_to_index_map[to_id])
            )
            pair_weights.append(weight)

        level_graph.add_vertices(entity_ids)
        level_graph.add_edges(reference_edge_pairs)
        level_graph.es["weight"] = pair_weights

        return {
            "graph": level_graph,
            "labels": [name for _, name in entities],
            "entity_id_to_index_map": entity_id_to_index_map,
            "index_to_entity_id_map": index_to_entity_id_map,
        }

    async def parse_partition(
        self,
        entity_ids: List[int],
        level: int,
        community_name_override: Optional["str"] = None,
        child_entities_override: Optional[QuerySet["Entity"]] = None,
        member_profiles: Optional[Dict[int, Counter]] = None,
    ) -> "Entity":
        """
        member_profiles (from entity_folder_profiles) adds each member's size and
        main folders to the summary prompt, largest first. Without them the LLM
        tends to name a merged community after whichever member stands out.
        """
        partition_entities = Entity.objects.filter(id__in=entity_ids)

        if len(entity_ids) == 1:
            # A community of one entity is just that entity, so copy its
            # name and description instead of asking the LLM to summarise it.
            child = partition_entities.get()
            community_name = child.name
            community_description = child.description
        else:
            # Only the heaviest internal references go into the prompt; merged
            # communities can hold hundreds, which made these prompts 100k+ tokens.
            partition_references = (
                Reference.objects.filter(
                    from_entity__in=entity_ids, to_entity__in=entity_ids
                )
                .distinct()
                .order_by("-weight", "id")[:MAX_COMMUNITY_SUMMARY_REFERENCES]
            )
            reference_summaries_map = {}
            for reference in partition_references:
                if reference.from_entity_id not in reference_summaries_map:
                    reference_summaries_map[reference.from_entity_id] = []
                reference_summaries_map[reference.from_entity_id].append(
                    reference.description
                )

            # We want to generate a text description for the community
            # by concatenating the descriptions of the entities in the community and
            # the references between them.
            # We then summarise the text description using the LLM and also name the community
            # using the LLM
            members = list(partition_entities)
            if member_profiles is not None:
                sizes = {
                    entity.id: sum(member_profiles.get(entity.id, Counter()).values())
                    for entity in members
                }
                total_size = sum(sizes.values())
                members.sort(key=lambda entity: -sizes[entity.id])

            description = ""
            for entity in members:
                description += entity.summary
                if member_profiles is not None and total_size:
                    description += "\n" + describe_folder_profile(
                        member_profiles.get(entity.id, Counter()),
                        total_size,
                        "this community",
                    )
                if entity.id in reference_summaries_map:
                    description += "\nReferences:" + "\n".join(
                        reference_summaries_map[entity.id]
                    )
                description += "\n\n"

            community_name, community_description = await LLM.summarise_community(
                description, is_higher_level=level > 0
            )

        new_level = level + 1
        child_entities = child_entities_override or partition_entities
        child_ids = {
            getattr(child, "pk", child) for child in child_entities
        }
        community_fields = dict(
            project=self,
            name=community_name_override or community_name,
            description=community_description,
            level=new_level,
            type=Entity.Type.HIGHER_LEVEL_ENTITY,
        )
        # Reuse a community only if it has exactly these children, so parsing
        # the same partition twice is idempotent. Matching on name and
        # description alone (get_or_create) merged distinct partitions whose
        # LLM summary came out the same, and the second child_entities.set
        # then dropped the first partition's members.
        for existing in Entity.objects.filter(**community_fields):
            if set(existing.child_entities.values_list("id", flat=True)) == child_ids:
                return existing
        community = Entity.objects.create(**community_fields)
        community.child_entities.set(child_entities)
        return community

    async def partition_wise_rollup(self, level: int) -> bool:
        # To rollup a graph, we need to detect communities in the graph
        # and then create a new entity for each community
        # by combining the entities in the community

        level_data = self.level_to_graph(level)
        level_graph = level_data["graph"]
        index_to_entity_id_map = level_data["index_to_entity_id_map"]

        node_count = level_graph.vcount()

        partitions = la.find_partition(
            level_graph,
            la.RBConfigurationVertexPartition,
            resolution_parameter=compute_resolution_param(node_count),
            weights="weight",
        )
        if not partitions or len(partitions) == node_count:
            return False

        member_profiles = self.entity_folder_profiles(level)
        partition_tasks = []
        for partition in partitions:
            entity_ids = [index_to_entity_id_map[index] for index in partition]
            partition_tasks.append(
                asyncio.create_task(
                    self.parse_partition(
                        entity_ids, level, member_profiles=member_profiles
                    )
                )
            )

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
        Reference.bulk_create_with_weights(flattened_references)

        return True

    async def nesting_wise_rollup(
        self, ignore_id_set: Optional[Set[int]] = None
    ) -> bool:
        # Here, we want to rollup the base level entities into higher level entities
        # and this will be based on the nesting of the entities i.e
        # - classes/methods/variables etc inside classes/functions get collapsed into the containing entity
        # - top level variables get grouped together based on the file they are in and named semantically based on the variables
        all_file_paths = (
            Entity.objects.filter(project=self, level=0)
            .values_list("file_path", flat=True)
            .distinct()
        )

        semaphore = asyncio.Semaphore(LLM.max_concurrent_requests)
        semaphored_parse_partition = semaphored_routine(semaphore, self.parse_partition)
        all_tasks = []
        entities_to_ignore = ignore_id_set or set()
        for file_path in all_file_paths:
            top_level_file_entities = Entity.get_top_level_entities_in_file(
                self, file_path
            )
            variable_entities = top_level_file_entities.filter(
                type=Entity.Type.VARIABLE
            )
            filtered_variable_entities = variable_entities.exclude(
                id__in=entities_to_ignore
            )
            # Two excludes, not one: exclude(a, b) only drops rows matching both,
            # which let every variable through here as well as into its file's
            # variable group, and re-rolled untouched entities on updates.
            other_entities = top_level_file_entities.exclude(
                type=Entity.Type.VARIABLE
            ).exclude(id__in=entities_to_ignore)

            if filtered_variable_entities.exists():
                # We are using the variable_entities not the filtered_variable_entities here
                # because we are checking that
                variable_entity_ids = list(
                    variable_entities.values_list("id", flat=True)
                )
                all_tasks.append(
                    asyncio.create_task(
                        semaphored_parse_partition(variable_entity_ids, 0)
                    )
                )

            for parent_entity in other_entities:
                all_children = parent_entity.all_nested_entities
                top_level_children = parent_entity.top_level_nested_entities
                entitiy_ids = [parent_entity.id] + list(
                    top_level_children.values_list("id", flat=True)
                )
                community_entity_ids = [parent_entity.id] + list(
                    all_children.values_list("id", flat=True)
                )
                all_tasks.append(
                    asyncio.create_task(
                        semaphored_parse_partition(
                            entitiy_ids, 0, child_entities_override=community_entity_ids
                        )
                    )
                )

        created_communities = cast(list[Entity], await asyncio.gather(*all_tasks))
        reference_tasks = []
        for community in created_communities:
            semaphored_generate_references = semaphored_routine(
                semaphore, community.generate_references
            )
            reference_tasks.append(
                asyncio.create_task(semaphored_generate_references())
            )

        references = await asyncio.gather(*reference_tasks)
        flattened_references = [
            reference
            for entity_references in references
            for reference in entity_references
        ]
        Reference.bulk_create_with_weights(flattened_references)

        return True

    async def rollup_graph(
        self, level: int, ignore_id_set: Optional[Set[int]] = None
    ) -> bool:
        if level == 0:
            rolled_up = await self.nesting_wise_rollup(ignore_id_set)
            self.create_file_nodes()
            self.create_folder_nodes()
            return rolled_up

        return await self.partition_wise_rollup(level)

    def entity_folder_profiles(self, level: int) -> Dict[int, Counter]:
        """
        For each entity at `level`, how many level-0 code entities sit under it,
        counted by folder (see profile_folder). Level-0 entities count as one in
        their own folder. File and folder nodes have no children, so they're
        empty. One query per level, walking up from level 1.
        """
        if level == 0:
            return {
                entity_id: Counter({profile_folder(file_path): 1})
                for entity_id, file_path in Entity.objects.filter(
                    project=self, level=0
                ).values_list("id", "file_path")
            }

        through = Entity.child_entities.through
        profiles: Dict[int, Counter] = {}
        for parent_id, file_path in through.objects.filter(
            from_entity__project=self, from_entity__level=1, to_entity__level=0
        ).values_list("from_entity_id", "to_entity__file_path"):
            profiles.setdefault(parent_id, Counter())[profile_folder(file_path)] += 1

        for current_level in range(2, level + 1):
            next_profiles: Dict[int, Counter] = {}
            for parent_id, child_id in through.objects.filter(
                from_entity__project=self, from_entity__level=current_level
            ).values_list("from_entity_id", "to_entity_id"):
                next_profiles.setdefault(parent_id, Counter()).update(
                    profiles.get(child_id, Counter())
                )
            profiles = next_profiles
        return profiles

    async def create_root_node(self, top_level: int) -> "Entity":
        # Called once the rollup has stopped finding merges, so top_level is
        # the highest level with entities. The root sits at level > 1, so an
        # incremental update deletes it with the other rebuilt higher levels.
        # A root at top_level was promoted by an earlier call (see below) and is
        # the project's top community, so keep it and promote it again.
        Entity.objects.filter(project=self, type=Entity.Type.ROOT).exclude(
            level=top_level
        ).delete()
        top_level_entities = list(Entity.objects.filter(project=self, level=top_level))

        if (
            len(top_level_entities) == 1
            and top_level >= 2
            and top_level_entities[0].type
            in (Entity.Type.HIGHER_LEVEL_ENTITY, Entity.Type.ROOT)
        ):
            # The rollup merged everything into one community, so that
            # community already is the whole project: make it the root rather
            # than wrap it in a root with a single child. Level 1 is never
            # promoted: it holds file and folder nodes and an incremental
            # update only rebuilds levels above it.
            root = top_level_entities[0]
            root.name = self.name[:255]
            root.type = Entity.Type.ROOT
            root.save(update_fields=["name", "type"])
            top_level -= 1
            top_level_entities = list(root.child_entities.all())
        else:
            root = Entity.objects.create(
                project=self,
                name=self.name[:255],
                level=top_level + 1,
                type=Entity.Type.ROOT,
            )
            root.child_entities.set(top_level_entities)
        if not top_level_entities:
            return root

        # One call: an overview of the top-level communities, largest first, so
        # the summary is weighted by how much of the project each one covers.
        profiles = self.entity_folder_profiles(top_level)
        sizes = {
            entity.id: sum(profiles.get(entity.id, Counter()).values())
            for entity in top_level_entities
        }
        total_size = sum(sizes.values()) or 1
        top_level_entities.sort(key=lambda entity: -sizes[entity.id])
        shown = top_level_entities[:MAX_ROOT_SUMMARY_AREAS]
        areas = [
            f"- {entity.name} ("
            + describe_folder_profile(
                profiles.get(entity.id, Counter()), total_size, "the project"
            )
            + f"): {entity.description}"
            for entity in shown
        ]
        if len(top_level_entities) > len(shown):
            areas.append(
                f"- ... and {len(top_level_entities) - len(shown)} smaller areas"
            )

        root.description = await LLM.summarise_project(self.name, "\n".join(areas))
        root.save(update_fields=["description"])
        return root

    def create_file_nodes(self) -> List["Entity"]:
        # Called from rollup_graph(0), right after the nesting rollup, and not
        # from generate_entities_at_file_path, because:
        # - file nodes link to level-1 entities, which only exist once the
        #   nesting rollup has run
        # - a file node in the database during the level-0 steps would be
        #   picked up as a top-level entity of its file (it has a file_path
        #   and no lines) and become its own level-1 community
        # - running it in rollup_graph(0) covers both a full index and an
        #   incremental update, and rebuilding every file node each time
        #   means no matching against old ones
        Entity.objects.filter(project=self, type=Entity.Type.FILE).delete()

        entities_by_file: Dict[str, List[Entity]] = {}
        for entity in Entity.get_top_level_entities(self).filter(level=0):
            entities_by_file.setdefault(entity.file_path, []).append(entity)

        limit = FILE_NODE_ENTITY_LIMIT
        file_nodes = []
        for file_path, entities in entities_by_file.items():
            shown = entities[:limit]
            hidden_count = len(entities) - len(shown)

            names = ", ".join(entity.name for entity in shown)
            if hidden_count:
                names += f", ... and {hidden_count} more"

            file_nodes.append(
                Entity(
                    project=self,
                    name=file_path[-255:],
                    file_path=file_path,
                    description=f"File {file_path}, which defines {names}",
                    level=1,
                    type=Entity.Type.FILE,
                )
            )
        file_nodes = Entity.objects.bulk_create(file_nodes)
        file_node_by_path = {node.file_path: node for node in file_nodes}

        level_one_entity_files = (
            Entity.objects.filter(
                project=self, level=1, type=Entity.Type.HIGHER_LEVEL_ENTITY
            )
            .values_list("id", "name", "child_entities__file_path")
            .distinct()
        )
        references = []
        for entity_id, entity_name, file_path in level_one_entity_files:
            file_node = file_node_by_path.get(file_path)
            if not file_node:
                continue
            references.append(
                Reference(
                    from_entity=file_node,
                    to_entity_id=entity_id,
                    type=ReferenceTypeChoices.FILE_MEMBERSHIP,
                    file_path=file_path,
                    description=f"The file {file_path} defines {entity_name}",
                )
            )
        Reference.bulk_create_with_weights(references)

        return file_nodes

    def create_folder_nodes(self) -> List["Entity"]:
        # Called from rollup_graph(0) right after create_file_nodes, because it
        # builds from the file nodes that call just made. Deleting file nodes
        # only removes the folder -> file references, not the folder nodes,
        # so this deletes and rebuilds them itself.
        Entity.objects.filter(project=self, type=Entity.Type.FOLDER).delete()

        file_nodes = list(
            Entity.objects.filter(project=self, type=Entity.Type.FILE).values_list(
                "id", "file_path"
            )
        )

        # The project root ("") is never a folder node
        files_by_folder: Dict[str, List[str]] = {}
        subfolders_by_folder: Dict[str, Set[str]] = {}
        for _, file_path in file_nodes:
            folder = os.path.dirname(file_path)
            if folder:
                files_by_folder.setdefault(folder, []).append(file_path)
            while folder:
                subfolders_by_folder.setdefault(folder, set())
                parent = os.path.dirname(folder)
                if parent:
                    subfolders_by_folder.setdefault(parent, set()).add(folder)
                folder = parent

        def name_list(paths: Iterable[str]) -> str:
            names = sorted(os.path.basename(path) for path in paths)
            shown = names[:FILE_NODE_ENTITY_LIMIT]
            text = ", ".join(shown)
            if len(names) > len(shown):
                text += f", ... and {len(names) - len(shown)} more"
            return text

        folder_nodes = []
        for folder in sorted(subfolders_by_folder):
            parts = []
            if files_by_folder.get(folder):
                parts.append(f"the files {name_list(files_by_folder[folder])}")
            if subfolders_by_folder[folder]:
                parts.append(f"the folders {name_list(subfolders_by_folder[folder])}")
            folder_nodes.append(
                Entity(
                    project=self,
                    name=folder[-255:],
                    file_path=folder,
                    description=f"Folder {folder}, which contains {' and '.join(parts)}",
                    level=1,
                    type=Entity.Type.FOLDER,
                )
            )
        folder_nodes = Entity.objects.bulk_create(folder_nodes)
        folder_node_by_path = {node.file_path: node for node in folder_nodes}

        def membership(to_entity_id: int, path: str) -> Reference:
            # Points from the folder to the file or subfolder at path
            folder = os.path.dirname(path)
            return Reference(
                from_entity=folder_node_by_path[folder],
                to_entity_id=to_entity_id,
                type=ReferenceTypeChoices.FOLDER_MEMBERSHIP,
                file_path=path,
                description=f"The folder {folder} contains {path}",
            )

        references = [
            membership(file_id, file_path)
            for file_id, file_path in file_nodes
            if os.path.dirname(file_path)
        ]
        references += [
            membership(node.id, node.file_path)
            for node in folder_nodes
            if os.path.dirname(node.file_path)
        ]
        Reference.bulk_create_with_weights(references)

        return folder_nodes

    def __str__(self):
        return self.name


class ProjectVisibility(models.Model):
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="visibilities"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_visibilities",
    )

    def __str__(self):
        return f"{self.user.username} can access {self.project.name}"


class UserAPIKey(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_key"
    )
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
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="entities"
    )
    name = models.CharField(max_length=255)
    description = models.TextField(null=True)
    level = models.IntegerField(default=0)

    description_embedding = VectorField(
        dimensions=settings.EMBEDDING_VECTOR_SIZE, blank=True, null=True
    )

    # Level 0 entities are the ones that are directly parsed from the codebase
    # Level 0 properties
    file_path = models.CharField(max_length=4096, null=True)
    start_line = models.IntegerField(null=True)
    end_line = models.IntegerField(null=True)
    start_col = models.IntegerField(null=True)
    content_hash = models.CharField(max_length=64, null=True)

    # Higher order entity properties
    # Consider switching to modelling this as a parent_entity relationship
    child_entities = models.ManyToManyField(
        "self", symmetrical=False, related_name="parent_entities"
    )

    class Meta:
        verbose_name_plural = "Entities"

    class Type(models.TextChoices):
        FUNCTION = "function"
        CLASS = "class"
        VARIABLE = "variable"
        INTERFACE = "interface"
        STRUCT = "struct"
        TYPE = "type"
        HIGHER_LEVEL_ENTITY = "higher_level_entity"
        FILE = "file"
        FOLDER = "folder"
        ROOT = "root"

    type = models.CharField(max_length=20, choices=Type.choices)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return (
            f"{self.type}: {self.name} ({self.file_path}:{self.start_line}-{self.end_line})"
            if self.level == 0
            else f"{self.type}: {self.name}"
        )

    @property
    def summary(self):
        return f"{self.type}: {self.name}\n{self.description}"

    @property
    def full_path(self):
        return os.path.join(self.project.root_dir, self.file_path)

    @property
    def parent_id(self) -> Optional[int]:
        parent_qs = cast(QuerySet[Entity], self.parent_entities.all())
        if parent_qs:
            return parent_qs[0].pk

    def is_single_entity_community(self) -> bool:
        return (
            self.type == Entity.Type.HIGHER_LEVEL_ENTITY
            and self.child_entities.count() == 1
        )

    @property
    def child_entity_ids(self) -> List[int]:
        return list(self.child_entities.values_list("id", flat=True))

    @property
    def scope(self) -> List[str]:
        curr_nesting_entity = self.get_nesting_entity()
        if not curr_nesting_entity:
            return []

        parent_scope = curr_nesting_entity.scope
        result = parent_scope + [
            f"{curr_nesting_entity.type}:{curr_nesting_entity.name}"
        ]
        return result

    @property
    def scope_str(self) -> str:
        """
        Returns the scope of the entity as a string.
        """
        return "->".join(self.scope)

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
        # This gets the nested entities that are
        # at the top level of the current entity
        nested_subquery = Entity.objects.filter(
            project=self.project,
            file_path=self.file_path,
            start_line__lt=OuterRef("start_line"),
            end_line__gte=OuterRef("end_line"),
            start_line__gt=self.start_line,
            end_line__lte=self.end_line,
        )

        top_level_nested_entities = (
            Entity.objects.filter(
                project=self.project,
                file_path=self.file_path,
                start_line__gt=self.start_line,
                end_line__lte=self.end_line,
            )
            .annotate(is_nested=Exists(nested_subquery))
            .filter(is_nested=False)
            .order_by("start_line")
        )

        return top_level_nested_entities

    def get_nesting_entity(self) -> Optional["Entity"]:
        file_entities = Entity.objects.filter(
            project=self.project, file_path=self.file_path
        )
        nesting_entities = (
            file_entities.filter(
                start_line__lte=self.start_line, end_line__gte=self.end_line
            )
            .exclude(pk=self.pk)
            .order_by("-start_line")
        )

        return nesting_entities.first()

    async def generate_descriptions(self):
        assert self.level == 0, "This method should only be called for level 0 entities"
        if self.description:
            return self
        definition_lines = DynamicParserSelector.select_parser(
            self.full_path
        ).get_lines(self.start_line, self.end_line)
        self.description = await LLM.summarise_entity(
            self.name, self.type, definition_lines
        )

        return self

    @staticmethod
    def get_top_level_entities(project: Project) -> QuerySet["Entity"]:
        # File and folder nodes have a file_path but no lines, so they would
        # never count as nested and must be left out explicitly
        all_entities = Entity.objects.filter(project=project).exclude(
            type__in=[Entity.Type.FILE, Entity.Type.FOLDER]
        )

        nested_subquery = all_entities.filter(
            start_line__lt=OuterRef("start_line"),
            end_line__gte=OuterRef("end_line"),
            file_path=OuterRef("file_path"),
        )

        top_level_entities = (
            all_entities.annotate(is_nested=Exists(nested_subquery))
            .filter(is_nested=False)
            .order_by("start_line")
        )

        return top_level_entities

    @staticmethod
    def get_top_level_entities_in_file(
        project: Project, file_path: str
    ) -> QuerySet["Entity"]:
        file_entities = Entity.objects.filter(
            project=project, file_path=file_path
        ).exclude(type__in=[Entity.Type.FILE, Entity.Type.FOLDER])

        nested_subquery = file_entities.filter(
            start_line__lt=OuterRef("start_line"),
            end_line__gte=OuterRef("end_line"),
        )

        top_level_entities_in_file = (
            file_entities.annotate(is_nested=Exists(nested_subquery))
            .filter(is_nested=False)
            .order_by("start_line")
        )

        return top_level_entities_in_file

    @staticmethod
    def generate_entities_at_file_path(project, relative_file_path) -> List["Entity"]:
        """
        Generate entities for a given file path.
        """
        file_path = os.path.join(project.root_dir, relative_file_path)
        parser = DynamicParserSelector.select_parser(file_path)
        if not parser:
            print(f"Parser not found for file: {file_path}")
            return []

        functions = [
            Entity(
                project=project,
                name=function["name"],
                file_path=relative_file_path,
                start_line=function["start_line"],
                end_line=function["end_line"],
                start_col=function["start_col"],
                content_hash=hashlib.sha256(
                    function["definition"].encode()
                ).hexdigest(),
                type=Entity.Type.FUNCTION,
            )
            for function in parser.get_functions()
        ]

        classes = [
            Entity(
                project=project,
                name=class_data["name"],
                file_path=relative_file_path,
                start_line=class_data["start_line"],
                end_line=class_data["end_line"],
                start_col=class_data["start_col"],
                content_hash=hashlib.sha256(
                    class_data["definition"].encode()
                ).hexdigest(),
                type=Entity.Type.CLASS,
            )
            for class_data in parser.get_classes()
        ]

        variables = [
            Entity(
                project=project,
                name=variable["name"],
                file_path=relative_file_path,
                start_line=variable["start_line"],
                end_line=variable["end_line"],
                start_col=variable["start_col"],
                content_hash=hashlib.sha256(
                    variable["definition"].encode()
                ).hexdigest(),
                type=Entity.Type.VARIABLE,
            )
            for variable in parser.get_top_level_variables()
        ]

        interfaces = [
            Entity(
                project=project,
                name=interface["name"],
                file_path=relative_file_path,
                start_line=interface["start_line"],
                end_line=interface["end_line"],
                start_col=interface["start_col"],
                content_hash=hashlib.sha256(
                    interface["definition"].encode()
                ).hexdigest(),
                type=Entity.Type.INTERFACE,
            )
            for interface in parser.get_interfaces()
        ]

        structs = [
            Entity(
                project=project,
                name=struct["name"],
                file_path=relative_file_path,
                start_line=struct["start_line"],
                end_line=struct["end_line"],
                start_col=struct["start_col"],
                content_hash=hashlib.sha256(struct["definition"].encode()).hexdigest(),
                type=Entity.Type.STRUCT,
            )
            for struct in parser.get_structs()
        ]

        types = [
            Entity(
                project=project,
                name=type_data["name"],
                file_path=relative_file_path,
                start_line=type_data["start_line"],
                end_line=type_data["end_line"],
                start_col=type_data["start_col"],
                content_hash=hashlib.sha256(
                    type_data["definition"].encode()
                ).hexdigest(),
                type=Entity.Type.TYPE,
            )
            for type_data in parser.get_types()
        ]

        data = []
        data.extend(functions)
        data.extend(classes)
        data.extend(variables)
        data.extend(interfaces)
        data.extend(structs)
        data.extend(types)

        return data

    async def generate_references_for_higher_level_entity(self) -> List["Reference"]:
        # TODO: Optimize this method
        assert self.type == Entity.Type.HIGHER_LEVEL_ENTITY
        other_entities = Entity.objects.filter(
            project=self.project, level=self.level
        ).exclude(id=self.id)
        references_out = Reference.objects.filter(
            from_entity__in=self.child_entities.all()
        )
        entities_referenced = references_out.values_list(
            "to_entity", flat=True
        ).distinct()
        other_entities_with_references = other_entities.filter(
            child_entities__in=entities_referenced
        ).distinct()

        async def process_reference(other_entity, reference_list):
            # Merged communities can share thousands of child references, so the
            # prompt would grow without bound. Describe only the heaviest ones,
            # name the next batch and count the rest; the weight still sums all.
            ranked_references = sorted(
                reference_list, key=lambda reference: reference.weight, reverse=True
            )
            described = ranked_references[:MAX_DESCRIBED_PAIR_REFERENCES]
            named = ranked_references[
                MAX_DESCRIBED_PAIR_REFERENCES : MAX_DESCRIBED_PAIR_REFERENCES
                + MAX_NAMED_PAIR_REFERENCES
            ]
            omitted_count = len(ranked_references) - len(described) - len(named)
            serialized_reference_list: List[Dict[str, Any]] = [
                {
                    "from_entity": reference.from_entity.name,
                    "to_entity": reference.to_entity.name,
                    "description": reference.description,
                }
                for reference in described
            ]
            serialized_reference_list += [
                {
                    "from_entity": reference.from_entity.name,
                    "to_entity": reference.to_entity.name,
                }
                for reference in named
            ]
            if omitted_count:
                serialized_reference_list.append(
                    {"omitted_references": omitted_count}
                )
            summarised_reference = await LLM.summarise_reference_list_between_concepts(
                {"name": self.name, "description": self.description},
                {"name": other_entity.name, "description": other_entity.description},
                serialized_reference_list,
            )
            return (
                other_entity,
                summarised_reference,
                sum([reference.weight for reference in reference_list]),
            )

        tasks = []
        for other_entity in other_entities_with_references:
            reference_list = Reference.objects.filter(
                from_entity__in=self.child_entities.all(),
                to_entity__in=other_entity.child_entities.all(),
            ).select_related("from_entity", "to_entity")
            if not reference_list:
                continue
            tasks.append(
                asyncio.create_task(process_reference(other_entity, reference_list))
            )

        results = await asyncio.gather(*tasks)
        references = []
        for other_entity, summarised_reference, weight in results:
            references.append(
                Reference(
                    from_entity=self,
                    to_entity=other_entity,
                    type=ReferenceTypeChoices.ENTITY_REFERENCE,
                    description=summarised_reference,
                    weight=weight,
                )
            )

        return references

    async def generate_references(
        self,
        entity_by_path_and_line: Dict[Tuple[str, int], "Entity"] = None,
        reference_map: Dict[Tuple[str, str, str, int], "Reference"] = None,
        reference_finder=None,
    ) -> List["Reference"]:
        """
        Generate references for this entity.
        """
        if self.type == Entity.Type.HIGHER_LEVEL_ENTITY:
            return await self.generate_references_for_higher_level_entity()
        else:
            assert reference_finder
            assert entity_by_path_and_line
            return await self.generate_external_references(
                reference_finder, entity_by_path_and_line, reference_map
            )

    async def generate_nested_entity_references(
        self, top_level_nested_entities: Optional[List["Entity"]] = None
    ) -> List["Reference"]:
        """
        NESTED_ENTITY references from this entity to each of its direct children,
        so the containing entity is the source and the nested one the target. Deeper
        descendants are covered when generate_external_references recurses into
        each child, so recursing here as well would create every one of them again.
        """
        if top_level_nested_entities is None:
            top_level_nested_entities = list(self.top_level_nested_entities)
        if not top_level_nested_entities:
            return []

        tasks = []

        self_parser = DynamicParserSelector.select_parser(self.full_path)

        async def process_reference(nested_entity: Entity):
            # The stored reference points parent -> child, but the prompt is
            # written from the nested entity's side so it carries the child's
            # code, not the whole parent's body once per child.
            # TODO: Figure out how to get the right reference type
            data = {
                "source_name": nested_entity.name,
                "source_type": nested_entity.type,
                "source_summary": nested_entity.description,
                "source_definition": self_parser.get_lines(
                    nested_entity.start_line, nested_entity.end_line
                ),
                "referenced_entity_name": self.name,
                "referenced_entity_type": self.type,
                "referenced_entity_summary": self.description,
                "reference_type": ReferenceTypeChoices.NESTED_ENTITY,
            }
            description = await LLM.summarise_reference_to_other_concept(data)
            return (
                self,
                nested_entity,
                ReferenceTypeChoices.NESTED_ENTITY,
                description,
            )

        for nested_entity in top_level_nested_entities:
            tasks.append(asyncio.create_task(process_reference(nested_entity)))

        results = await asyncio.gather(*tasks)

        references = []
        for from_entity, to_entity, reference_type, description in results:
            references.append(
                Reference(
                    from_entity=from_entity,
                    to_entity=to_entity,
                    type=reference_type,
                    description=description,
                )
            )

        return references

    async def generate_external_references(
        self,
        reference_finder: ReferenceFinder,
        entity_map: Dict[Tuple[str, int], "Entity"],
        reference_map: Dict[Tuple[str, str, str, int], "Reference"],
    ) -> List["Reference"]:
        top_level_nested_entities = list(self.top_level_nested_entities)
        nested_entity_references_tasks = []
        for nested_entity in top_level_nested_entities:
            nested_entity_references_tasks.append(
                asyncio.create_task(
                    nested_entity.generate_external_references(
                        reference_finder, entity_map, reference_map
                    )
                )
            )

        nested_entity_references = await asyncio.gather(*nested_entity_references_tasks)
        flattened_nested_entity_references = [
            reference
            for nested_references in nested_entity_references
            for reference in nested_references
        ]
        nested_references = await self.generate_nested_entity_references(
            top_level_nested_entities
        )

        parsers: Dict[str, TreeSitterParser] = {
            self.full_path: DynamicParserSelector.select_parser(self.full_path)
        }
        self_parser = parsers[self.full_path]
        raw_references = await self_parser.find_references(
            reference_finder,
            self.name,
            self.type,
            self.start_line - 1,
            self.start_col - 1,
            self.file_path,
            self.project.root_dir,
        )
        references = []
        for raw_reference in raw_references:
            reference_type = raw_reference["reference_type"]
            definition_line_number = raw_reference["definition_line_number"]
            definition_rel_path = raw_reference["definition_rel_path"]
            referencing_entity = entity_map.get(
                (definition_rel_path, definition_line_number)
            )
            if not referencing_entity:
                continue

            existing_reference = reference_map.get(
                (
                    referencing_entity.name,
                    self.name,
                    reference_type,
                    definition_line_number,
                )
            )
            if existing_reference:
                continue

            references.append(
                Reference(
                    from_entity=referencing_entity,
                    to_entity=self,
                    type=reference_type,
                    file_path=definition_rel_path,
                    start_line=definition_line_number,
                )
            )

        return references + nested_references + flattened_nested_entity_references

    @classmethod
    async def batch_set_embedding_vectors(cls, entity_ids: List[int]) -> None:
        # TODO: Optimize this method
        batch_size = 300
        entities = Entity.objects.filter(id__in=entity_ids).exclude(
            Q(description="") | Q(description=None)
        )
        async for i in asyncify_iter(range(0, len(entities), batch_size)):
            batch = entities[i : i + batch_size]
            embeddings = await LLM.aget_embedding_vectors(
                [entity.description for entity in batch]
            )
            for entity, embedding in zip(batch, embeddings):
                entity.description_embedding = embedding
                entity.save()


# We intentionally omit ENTITY_REFERENCE from the WEIGHT_MAP
# because we want to give it a sum of the aggregated weights
WEIGHT_MAP = {
    ReferenceTypeChoices.FILE_MEMBERSHIP: 1,
    ReferenceTypeChoices.FOLDER_MEMBERSHIP: 1,
    ReferenceTypeChoices.DIRECT_REFERENCE: 2,
    ReferenceTypeChoices.CLASS_INHERITANCE: 4,
    ReferenceTypeChoices.NESTED_ENTITY: 10,
    ReferenceTypeChoices.CLASS_VARIABLE: 10,
}
DEFAULT_WEIGHT = 2  # function_call, decorator, metaclass_reference, type_extension

# Caps on the child references sent when summarising how two communities relate
# (Entity.generate_references_for_higher_level_entity).
MAX_DESCRIBED_PAIR_REFERENCES = 30
MAX_NAMED_PAIR_REFERENCES = 100
# Cap on the internal reference descriptions sent when summarising a community
# (Project.parse_partition).
MAX_COMMUNITY_SUMMARY_REFERENCES = 100
# Most top-level communities described when summarising the root node
# (Project.create_root_node); the rest are only counted.
MAX_ROOT_SUMMARY_AREAS = 50
# Folder depth used to profile communities, e.g. "django/db/models"
PROFILE_FOLDER_DEPTH = 3
# Folders listed per member in a community or root summary prompt
PROFILE_FOLDERS_SHOWN = 3


def profile_folder(file_path: Optional[str]) -> str:
    folder = os.path.dirname(file_path or "")
    if not folder:
        return "(project root)"
    return "/".join(folder.split("/")[:PROFILE_FOLDER_DEPTH])


def describe_folder_profile(profile: Counter, total_size: int, whole: str) -> str:
    """
    e.g. "size: 5472 code entities, 44% of the project; main folders:
    django/db/models 52%, django/contrib/gis 23%"
    """
    size = sum(profile.values())
    text = f"size: {size} code entities, {size / total_size:.0%} of {whole}"
    if size:
        folders = ", ".join(
            f"{folder} {count / size:.0%}"
            for folder, count in profile.most_common(PROFILE_FOLDERS_SHOWN)
        )
        text += f"; main folders: {folders}"
    return text


class Reference(models.Model):
    # TODO: Add constraint to ensure that from_entity and to_entity are not the same
    # And that both entities are from the same project
    from_entity = models.ForeignKey(
        Entity, on_delete=models.CASCADE, related_name="references"
    )
    to_entity = models.ForeignKey(
        Entity, on_delete=models.CASCADE, related_name="referenced_by"
    )

    description = models.TextField(null=True)
    description_embedding = VectorField(
        dimensions=settings.EMBEDDING_VECTOR_SIZE, blank=True, null=True
    )

    # This is nullable because of higher level entities
    file_path = models.CharField(max_length=4096, null=True)
    start_line = models.IntegerField(null=True)

    weight = models.IntegerField(default=1)

    type = models.CharField(max_length=40, choices=ReferenceTypeChoices.choices)
    metadata = models.JSONField(null=True)

    def __str__(self):
        return f"{self.from_entity.name} references {self.to_entity.name}"

    def apply_default_weight(self) -> None:
        if self.type == ReferenceTypeChoices.ENTITY_REFERENCE:
            # we don't want to change the weight for entity references
            return
        self.weight = WEIGHT_MAP.get(self.type, DEFAULT_WEIGHT)

    def save(self, *args, **kwargs):
        self.apply_default_weight()
        super().save(*args, **kwargs)

    @classmethod
    def bulk_create_with_weights(
        cls, references: Iterable["Reference"]
    ) -> List["Reference"]:
        """
        bulk_create skips save(), so use this instead to apply the default weights.
        """
        references = list(references)
        for reference in references:
            reference.apply_default_weight()
        return cls.objects.bulk_create(references)

    async def generate_description(self) -> "Reference":
        definition_full_path = os.path.join(
            self.from_entity.project.root_dir, self.file_path
        )
        definition_file_parser = DynamicParserSelector.select_parser(
            definition_full_path
        )

        data = {
            "source_name": self.from_entity.name,
            "source_type": self.from_entity.type,
            "source_summary": self.from_entity.description,
            "source_definition": definition_file_parser.get_lines(
                self.start_line, self.start_line
            ),
            "referenced_entity_name": self.to_entity.name,
            "referenced_entity_type": self.to_entity.type,
            "referenced_entity_summary": self.to_entity.description,
            "reference_type": self.type,
        }
        description = await LLM.summarise_reference_to_other_concept(data)
        self.description = description
        return self

    @classmethod
    async def batch_set_embedding_vectors(cls, reference_ids: List[int]) -> None:
        batch_size = 300
        references = Reference.objects.filter(id__in=reference_ids)
        for i in range(0, len(references), batch_size):
            batch = references[i : i + batch_size]
            embeddings = await LLM.aget_embedding_vectors(
                [reference.description for reference in batch]
            )
            for reference, embedding in zip(batch, embeddings):
                reference.description_embedding = embedding
                reference.save()


class Conversation(models.Model):
    project_visibility = models.ForeignKey(
        ProjectVisibility, on_delete=models.CASCADE, related_name="conversations"
    )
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

    @staticmethod
    def serialize_turns(turns: QuerySet["ConversationTurn"]) -> List[Dict[str, str]]:
        """
        Serialize a queryset of ConversationTurn objects.
        """
        return [
            {
                "role": turn.role,
                "content": turn.content,
            }
            for turn in turns
        ]

    def get_recent_turns(self, limit: int = 5) -> QuerySet["ConversationTurn"]:
        """
        Get the most recent conversation turns.
        """
        return self.turns.order_by("created_at")[:limit]

    def get_serialized_recent_turns(self, limit: int = 5) -> List[Dict[str, str]]:
        """
        Get the most recent conversation turns serialized.
        """
        return [turn.serialize() for turn in self.get_recent_turns(limit)]

    def add_turn(self, role: "ConversationTurn.ConversationRole", content: str):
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

    class TurnType(models.TextChoices):
        MESSAGE = "message"
        FUNCTION_CALL = "function_call"
        FUNCTION_CALL_OUTPUT = "function_call_output"

    turn_type = models.CharField(
        max_length=20, choices=TurnType.choices, default=TurnType.MESSAGE
    )
    metadata = models.JSONField(null=True, blank=True)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="turns"
    )
    role = models.CharField(max_length=255, choices=ConversationRole.choices)
    content = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.role}: {self.content}"

    def serialize(self) -> Dict[str, str]:
        """
        Serialize the conversation turn.
        """
        if (
            self.turn_type == ConversationTurn.TurnType.MESSAGE
            and self.role == ConversationTurn.ConversationRole.USER
        ):
            return {
                "role": self.role,
                "content": self.content,
            }
        else:
            return self.metadata


class FileMetadata(models.Model):
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="file_metadata"
    )
    file_path = models.CharField(max_length=4096)
    last_modified = models.DateTimeField()
    content_hash = models.CharField(max_length=64, null=True)

    class Meta:
        unique_together = ("project", "file_path")

    def __str__(self):
        return f"{self.project.name} - {self.file_path}"

    @staticmethod
    def generate_metadata_for_project(
        project: "Project",
    ) -> Tuple[List["FileMetadata"], List["FileMetadata"]]:
        """
        Generate file metadata for all files in the project.
        """
        new_file_metadata_list = []
        update_file_metadata_list = []

        project_files_qs = project.entities.filter(level=0).only("file_path").distinct()
        project_files = project_files_qs.values_list("file_path", flat=True)

        project_metadata = FileMetadata.objects.filter(
            project=project, file_path__in=project_files
        )
        exisiting_metadata_by_path = {
            metadata.file_path: metadata for metadata in project_metadata
        }

        for file_path in project_files:
            full_path = os.path.join(project.root_dir, file_path)
            if not os.path.exists(full_path):
                continue

            last_modified = datetime.fromtimestamp(os.path.getmtime(full_path))
            last_modified_utc = timezone.make_aware(last_modified).astimezone(pytz.utc)
            content_hash = hashlib.sha256(open(full_path, "rb").read()).hexdigest()
            if file_path in exisiting_metadata_by_path:
                existing_metadata = exisiting_metadata_by_path[file_path]
                if existing_metadata.content_hash == content_hash:
                    continue

                existing_metadata.last_modified = last_modified_utc
                existing_metadata.content_hash = content_hash
                update_file_metadata_list.append(existing_metadata)
            else:
                file_metadata = FileMetadata(
                    project=project,
                    file_path=file_path,
                    last_modified=last_modified_utc,
                    content_hash=content_hash,
                )
                new_file_metadata_list.append(file_metadata)

        created_metadata = []
        updated_metadata = []

        if update_file_metadata_list:
            updated_metadata = FileMetadata.objects.bulk_update(
                update_file_metadata_list, ["last_modified", "content_hash"]
            )
        if new_file_metadata_list:
            created_metadata = FileMetadata.objects.bulk_create(new_file_metadata_list)

        return (created_metadata, updated_metadata)
