from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase

from indexer.models import Entity, Project
from indexer.tests.utils import force_disconnect_all


# parse_partition is async, so like test_incremental_update.py this uses a
# TransactionTestCase so the async call sees the rows created in setUp.
class TestSingleEntityCommunities(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Single Entity Communities Project",
            root_dir="/tmp/single_entity_communities_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )
        self.top_level_func = self._function("top_level_func", 1, 2)
        self.helper = self._function("helper", 4, 5)

    def tearDown(self):
        # Close the connections opened by async_to_sync's event loop so the
        # test database can be dropped.
        force_disconnect_all()

    def _function(self, name, start_line, end_line):
        return Entity.objects.create(
            project=self.project,
            name=name,
            type=Entity.Type.FUNCTION,
            level=0,
            file_path="update_test.py",
            start_line=start_line,
            end_line=end_line,
            start_col=1,
            description=f"Description of {name}",
            description_summary=f"Summary of {name}",
        )

    def test_single_entity_partition_skips_llm(self):
        with patch(
            "indexer.llm.LLM.summarise_community", new=AsyncMock()
        ) as summarise_community:
            first = async_to_sync(self.project.parse_partition)(
                [self.top_level_func.id], 0
            )
            second = async_to_sync(self.project.parse_partition)(
                [self.top_level_func.id], 0
            )

        summarise_community.assert_not_called()
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.level, 1)
        self.assertEqual(first.name, "top_level_func")
        self.assertEqual(first.description, "Description of top_level_func")
        self.assertEqual(first.description_summary, "Summary of top_level_func")
        self.assertEqual(first.child_entity_ids, [self.top_level_func.id])
        self.assertTrue(first.is_single_entity_community())

    def test_multi_entity_partition_calls_llm(self):
        with patch(
            "indexer.llm.LLM.summarise_community",
            new=AsyncMock(return_value=("Helpers", "Helper functions")),
        ) as summarise_community:
            community = async_to_sync(self.project.parse_partition)(
                [self.top_level_func.id, self.helper.id], 0
            )

        summarise_community.assert_called_once()
        self.assertEqual(community.name, "Helpers")
        self.assertFalse(community.is_single_entity_community())
        self.assertFalse(self.top_level_func.is_single_entity_community())
