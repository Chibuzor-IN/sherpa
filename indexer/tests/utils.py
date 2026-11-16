import hashlib
import textwrap

from contextlib import contextmanager

from django.db import connections
from django.db.utils import OperationalError

from typing import Dict, List, Tuple
from unittest.mock import AsyncMock, patch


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

    async def summarise_community_stub(description, is_higher_level=False):
        return (
            f"Stub community {hashlib.sha256(description.encode()).hexdigest()[:8]}",
            f"Stub community description for: {description[:40]}...",
        )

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
            "indexer.llm.LLM.summarise_community",
            new=AsyncMock(side_effect=summarise_community_stub),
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
