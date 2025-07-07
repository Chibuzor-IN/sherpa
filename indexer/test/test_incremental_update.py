import os
import shutil
import textwrap

from asgiref.sync import async_to_sync

from typing import Dict, List, Tuple
from unittest.mock import patch, AsyncMock

from contextlib import contextmanager

from django.db import connections
from django.test import TransactionTestCase
from django.db.utils import OperationalError

from indexer.constants import ReferenceTypeChoices
from indexer.models import Entity, FileMetadata, Project, Reference
from indexer.model_utils.project import ProjectUtil


def force_disconnect_all():
    # Workaround for connections from event loop not being closed properly
    # This is necessary to ensure that the test database can be dropped after tests.
    # https://stackoverflow.com/a/57000493
    def close_sessions(conn):
        close_sessions_query = """
            SELECT pg_terminate_backend(pg_stat_activity.pid) FROM pg_stat_activity WHERE
                datname = current_database() AND
                pid <> pg_backend_pid();
        """
        with conn.cursor() as cursor:
            try:
                cursor.execute(close_sessions_query)
            except OperationalError:
                # We get kicked out after closing.
                pass

    for alias in connections:
        connections[alias].close()
        close_sessions(connections[alias])


# TODO: Maybe move to a separate file if it grows too large.
@contextmanager
def parsing_mocks(
    reference_by_path_and_coordinates: Dict[Tuple[str, int, int], Tuple[str, int, int]],
    reference_list_by_definition: Dict[Tuple[str, int, int], List[Tuple[int, str]]],
):
    async def find_definition_stub(
        reference_full_path: str,
        reference_start_line_idx: int,
        reference_start_col_idx: int,
    ):
        return reference_by_path_and_coordinates.get(
            (reference_full_path, reference_start_line_idx, reference_start_col_idx),
            None,
        )

    async def find_references_stub(
        reference_full_path, reference_start_line_idx, reference_start_col_idx
    ):
        if reference_list_by_definition is not None:
            return reference_list_by_definition.get(
                (
                    reference_full_path,
                    reference_start_line_idx,
                    reference_start_col_idx,
                ),
                [],
            )
        return []

    async def summarise_reference_stub(data):
        return f"Stub summary for {data.get('source_name')} -> {data.get('referenced_entity_name')}"

    async def summarise_entity_stub(name, type_, definition_lines):
        return f"Stub entity summary for {name} ({type_})"

    async def summarise_entity_description_stub(description):
        return f"Stub entity description summary for: {description[:20]}..."

    async def summarise_reference_list_between_concepts_stub(
        source, target, reference_list
    ):
        return f"Stub summary for {source.get('name')} <-> {target.get('name')} with {len(reference_list)} refs"

    with (
        patch("indexer.reference_finder.ReferenceFinder") as MockReferenceFinder,
        patch("indexer.models.ReferenceFinder", MockReferenceFinder),
        patch("indexer.parser.base.ReferenceFinder", MockReferenceFinder),
        patch(
            "indexer.llm.LLM.summarise_reference_to_other_concept",
            new=AsyncMock(side_effect=summarise_reference_stub),
        ),
        patch(
            "indexer.llm.LLM.summarise_entity",
            new=AsyncMock(side_effect=summarise_entity_stub),
        ),
        patch(
            "indexer.llm.LLM.summarise_entity_description",
            new=AsyncMock(side_effect=summarise_entity_description_stub),
        ),
        patch(
            "indexer.llm.LLM.summarise_reference_list_between_concepts",
            new=AsyncMock(side_effect=summarise_reference_list_between_concepts_stub),
        ),
    ):
        mock_instance = MockReferenceFinder.return_value
        mock_instance.find_definition = AsyncMock(side_effect=find_definition_stub)
        mock_instance.find_references = AsyncMock(side_effect=find_references_stub)
        yield


def format_source_code_str(source_code: str) -> str:
    """
    Helper function to format the source code for testing.
    It removes leading whitespace and ensures consistent formatting.
    """
    return textwrap.dedent(source_code).lstrip("\n")


# This has to be a TransactionTestCase because the asyncio loop in ProjectUtil.incremental_index will
# get a new db connection and so wouldn't see the changes made by the pending transaction in the main loop.
class TestIncrementalUpdate(TransactionTestCase):
    # This class is used to test the incremental update functionality of the indexer.
    def setUp(self):
        # Here we'd set up the steady state for the incremental update tests.
        # So we'd have an indexed project and in various tests modify it to test the incremental update.
        source_code = """
        TOP_LEVEL_VAR_1 = 1
        TOP_LEVEL_VAR_2 = 2
        TOP_LEVEL_VAR_3 = 3

        def top_level_func():
            print("This is a top-level function. ", TOP_LEVEL_VAR_1)

        class Test():
          def __init__(self):
              self.name = "Test Entity"
              self.description = "This is a test entity for unit testing purposes."
              self.attributes = {"key1": "value1", "key2": "value2"}
              self.related_entities = []

          def host_func(self):
              def nested_func():
                  def nested_nested_func():
                      print("This is a nested function inside a host function.")
        """
        self.source_code = format_source_code_str(source_code)
        self.file_path = "update_test.py"
        curr_dir = os.path.dirname(os.path.abspath(__file__))
        project_full_root_dir = os.path.join(curr_dir, "tmp")
        self.project = Project.objects.create(
            name="Test Project",
            root_dir=project_full_root_dir,
            language_type=Project.LanguageTypeChoices.PYTHON,
        )
        full_path = os.path.join(self.project.root_dir, self.file_path)
        init_path = os.path.join(self.project.root_dir, "__init__.py")
        os.mkdir(self.project.root_dir)
        with open(init_path, "w+"):
            pass
        with open(full_path, "w+") as f:
            f.write(self.source_code)

        # TODO: Add content_hash to entities
        entities = [
            Entity(
                project=self.project,
                name="TOP_LEVEL_VAR_1",
                type=Entity.Type.VARIABLE,
                level=0,
                file_path=self.file_path,
                start_line=1,
                end_line=1,
                start_col=1,
            ),
            Entity(
                project=self.project,
                name="TOP_LEVEL_VAR_2",
                type=Entity.Type.VARIABLE,
                level=0,
                file_path=self.file_path,
                start_line=2,
                end_line=2,
                start_col=1,
            ),
            Entity(
                project=self.project,
                name="TOP_LEVEL_VAR_3",
                type=Entity.Type.VARIABLE,
                level=0,
                file_path=self.file_path,
                start_line=3,
                end_line=3,
                start_col=1,
            ),
            Entity(
                project=self.project,
                name="top_level_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=5,
                end_line=6,
                start_col=5,
            ),
            Entity(
                project=self.project,
                name="Test",
                type=Entity.Type.CLASS,
                level=0,
                file_path=self.file_path,
                start_line=8,
                end_line=18,
                start_col=9,
            ),
            Entity(
                project=self.project,
                name="__init__",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=9,
                end_line=13,
                start_col=7,
            ),
            Entity(
                project=self.project,
                name="host_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=15,
                end_line=18,
                start_col=7,
            ),
            Entity(
                project=self.project,
                name="nested_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=16,
                end_line=18,
                start_col=13,
            ),
            Entity(
                project=self.project,
                name="nested_nested_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=17,
                end_line=18,
                start_col=19,
            ),
        ]
        created_entiies = Entity.objects.bulk_create(entities)
        (
            self.var1,
            self.var2,
            self.var3,
            self.top_func,
            self.test_class,
            self.init_method,
            self.host_func,
            self.nested_func,
            self.nested_nested_func,
        ) = created_entiies

        references = [
            Reference(
                from_entity=self.top_func,
                to_entity=self.var1,
                description="Reference from top_level_func to TOP_LEVEL_VAR_1",
                file_path=self.file_path,
                start_line=6,
                type=ReferenceTypeChoices.DIRECT_REFERENCE,
            ),
            Reference(
                from_entity=self.init_method,
                to_entity=self.test_class,
                description="Reference from __init__ to Test class",
                file_path=self.file_path,
                start_line=9,
                type=ReferenceTypeChoices.NESTED_ENTITY,
            ),
            Reference(
                from_entity=self.host_func,
                to_entity=self.test_class,
                description="Reference from host_func to Test class",
                file_path=self.file_path,
                start_line=15,
                type=ReferenceTypeChoices.NESTED_ENTITY,
            ),
            Reference(
                from_entity=self.nested_func,
                to_entity=self.host_func,
                description="Reference from nested_func to host_func",
                file_path=self.file_path,
                start_line=16,
                type=ReferenceTypeChoices.NESTED_ENTITY,
            ),
            Reference(
                from_entity=self.nested_nested_func,
                to_entity=self.nested_func,
                description="Reference from nested_nested_func to nested_func",
                file_path=self.file_path,
                start_line=17,
                type=ReferenceTypeChoices.NESTED_ENTITY,
            ),
        ]
        created_references = Reference.objects.bulk_create(references)
        (
            self.ref_top_func_var1,
            self.ref_init_method_class,
            self.ref_host_func_class,
            self.ref_nested_func_host_func,
            self.ref_nested_nested_func_nested_func,
        ) = created_references

        FileMetadata.generate_metadata_for_project(self.project)
        return super().setUp()

    def test_new_file_added(self):
        new_file_source = """
        from .update_test import Test

        def test_function():
            test_instance = Test()
            print(test_instance.name)
        """
        new_file_path = "new_file.py"
        full_path = os.path.join(self.project.root_dir, new_file_path)
        with open(full_path, "w+") as f:
            f.write(format_source_code_str(new_file_source))

        def get_full_path(rel_path):
            return os.path.join(self.project.root_dir, rel_path)

        test_file_path = get_full_path(self.file_path)
        new_file_full_path = get_full_path(new_file_path)
        # Map of (file_path, start_line, start_col) to (entity_name, start_line, start_col)
        reference_by_path_and_coordinates: Dict[
            Tuple[str, int, int], Tuple[str, int, int]
        ] = {
            (test_file_path, 5, 44): (test_file_path, 0),
            (new_file_full_path, 3, 20): (test_file_path, 7),
        }

        reference_list_by_definition: Dict[
            Tuple[str, int, int], List[Tuple[int, str]]
        ] = {
            # TOP_LEVEL_VAR_1 defined at (test_file_path, 1, 0)
            (test_file_path, 1, 0): [
                (5, test_file_path),  # referenced in top_level_func at line 5
            ],
            (
                test_file_path,
                self.test_class.start_line - 1,
                self.test_class.start_col - 1,
            ): [
                (3, new_file_full_path),  # referenced in new_file.py at line 4
            ],
        }
        with parsing_mocks(
            reference_by_path_and_coordinates, reference_list_by_definition
        ):
            async_to_sync(ProjectUtil.incremental_index)(self.project)

        new_file_entities = Entity.objects.filter(file_path=new_file_path)
        self.assertTrue(new_file_entities.count() == 1)
        self.assertTrue(
            new_file_entities.first().name == "test_function",
            "New file should contain the test_function entity.",
        )

        test_function_entity = new_file_entities.get()
        # Assert that there is a reference to the Test class from new_file.py
        test_class_entity = Entity.objects.get(name="Test", file_path=self.file_path)
        references_to_test = Reference.objects.filter(
            from_entity=test_function_entity,
            to_entity=test_class_entity,
            file_path=new_file_path,
        )
        self.assertTrue(
            references_to_test.exists(),
            "Reference to Test class from new_file.py should exist.",
        )

    def test_new_entity_added(self):
        # Save the original contents of update_test.py
        full_path = os.path.join(self.project.root_dir, self.file_path)
        with open(full_path, "r") as f:
            original_contents = f.read()
        insert_idx = 3  # after the 3 top-level vars
        try:
            # Insert new entity right after the top level variables (after line insert_idx)
            lines = original_contents.splitlines()
            new_entity_code = ["def another_func():", "    print(TOP_LEVEL_VAR_2)", ""]
            updated_lines = lines[:insert_idx] + new_entity_code + lines[insert_idx:]
            with open(full_path, "w") as f:
                f.write(format_source_code_str("\n".join(updated_lines)))

            # Prepare mocks for the new reference and entity
            def get_full_path(rel_path):
                return os.path.join(self.project.root_dir, rel_path)

            test_file_path = get_full_path(self.file_path)

            # We are using insert_idx+1 because the reference to TOP_LEVEL_VAR_2
            # is on the next line after the new function definition.
            reference_by_path_and_coordinates = {
                (test_file_path, insert_idx + 1, 10): (
                    test_file_path,
                    1,
                    0,
                ),  # another_func references TOP_LEVEL_VAR_2
            }
            reference_list_by_definition = {
                (test_file_path, self.var2.start_line - 1, 0): [
                    (
                        insert_idx + 1,
                        test_file_path,
                    ),  # referenced in another_func at line insert_idx+1
                ],
            }
            with parsing_mocks(
                reference_by_path_and_coordinates, reference_list_by_definition
            ):
                async_to_sync(ProjectUtil.incremental_index)(self.project)

            # Assert all entities are present
            expected_entity_names = {
                "TOP_LEVEL_VAR_1",
                "TOP_LEVEL_VAR_2",
                "TOP_LEVEL_VAR_3",
                "top_level_func",
                "Test",
                "__init__",
                "host_func",
                "nested_func",
                "nested_nested_func",
                "another_func",
            }
            entities = Entity.objects.filter(file_path=self.file_path)
            entity_names = set(entities.values_list("name", flat=True))
            self.assertEqual(
                entity_names,
                expected_entity_names,
                "All entities should be present after update.",
            )

            # Assert the new reference is generated correctly
            another_func_entity = entities.get(name="another_func")
            var2_entity = entities.get(name="TOP_LEVEL_VAR_2")
            ref = Reference.objects.filter(
                from_entity=another_func_entity,
                to_entity=var2_entity,
                file_path=self.file_path,
            )
            self.assertTrue(
                ref.exists(),
                "Reference from another_func to TOP_LEVEL_VAR_2 should exist.",
            )

            # Assert all entities have correct and updated start/end lines (offset correctly)
            # We'll check that the start/end_lines of all entities are offset by +insert_idx if they were after the insertion point
            # Map of original start/end lines for each entity (from setUp), now 0-based indexes
            original_lines = {
                "TOP_LEVEL_VAR_1": (0, 0),
                "TOP_LEVEL_VAR_2": (1, 1),
                "TOP_LEVEL_VAR_3": (2, 2),
                "top_level_func": (4, 5),
                "Test": (7, 17),
                "__init__": (8, 12),
                "host_func": (14, 17),
                "nested_func": (15, 17),
                "nested_nested_func": (16, 17),
            }
            for entity in entities:
                if entity.name == "another_func":
                    self.assertEqual(
                        (entity.start_line - 1, entity.end_line - 1),
                        (insert_idx, insert_idx + 1),
                    )
                else:
                    orig_start, orig_end = original_lines[entity.name]
                    if orig_start > insert_idx:
                        self.assertEqual(entity.start_line - 1, orig_start + insert_idx)
                        self.assertEqual(entity.end_line - 1, orig_end + insert_idx)
                    else:
                        self.assertEqual(entity.start_line - 1, orig_start)
                        self.assertEqual(entity.end_line - 1, orig_end)
        finally:
            # Restore the original contents using format_source_code_str
            with open(full_path, "w") as f:
                f.write(format_source_code_str(original_contents))

    def test_entities_deleted(self):
        # Remove three entities by updating the file: TOP_LEVEL_VAR_2, host_func, and nested_func
        full_path = os.path.join(self.project.root_dir, self.file_path)
        with open(full_path, "r") as f:
            original_contents = f.read()
        lines = original_contents.splitlines(keepends=True)
        try:
            # Remove line 2 (TOP_LEVEL_VAR_2), lines 15-18 (host_func and nested_func)
            # Lines are 0-based, so line 2 is index 1, lines 15-18 are 14-17
            updated_lines = [
                line for i, line in enumerate(lines) if i != 1 and not (14 <= i <= 17)
            ]
            with open(full_path, "w") as f:
                f.writelines(updated_lines)

            # Prepare mocks for incremental indexing (no references for deleted entities)
            reference_by_path_and_coordinates = {}
            reference_list_by_definition = {}
            with parsing_mocks(
                reference_by_path_and_coordinates, reference_list_by_definition
            ):
                async_to_sync(ProjectUtil.incremental_index)(self.project)

            # Get the remaining entity names
            remaining_entities = set(
                Entity.objects.filter(file_path=self.file_path).values_list(
                    "name", flat=True
                )
            )
            expected_entities = {
                "TOP_LEVEL_VAR_1",
                "TOP_LEVEL_VAR_3",
                "top_level_func",
                "Test",
                "__init__",
            }
            self.assertEqual(
                remaining_entities,
                expected_entities,
                "Entities after deletion do not match expected set.",
            )
        finally:
            # Restore the original file content
            with open(full_path, "w") as f:
                f.write(self.source_code)

    def tearDown(self):
        # Clean up the project and its entities after each test.
        self.project.delete()
        project_root = self.project.root_dir
        if os.path.exists(project_root):
            shutil.rmtree(project_root)
        force_disconnect_all()
