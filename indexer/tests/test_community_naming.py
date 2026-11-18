from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase

from indexer.models import Entity, Project
from indexer.tests.utils import force_disconnect_all


# parse_partition is async, so this uses a TransactionTestCase so the async
# call sees the rows created in setUp.
class TestCommunityNaming(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Community Naming Project",
            root_dir="/tmp/community_naming_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )
        # Top A covers three db functions and one forms function, Top B one forms function
        db = [self._code(f"db_{i}", f"pkg/db/models/m{i}.py") for i in range(3)]
        forms = [self._code(f"forms_{i}", f"pkg/forms/f{i}.py") for i in range(2)]
        low_a = self._community("Low A", 1, db + forms[:1])
        low_b = self._community("Low B", 1, forms[1:])
        self.top_a = self._community("Top A", 2, [low_a])
        self.top_b = self._community("Top B", 2, [low_b])

    def tearDown(self):
        force_disconnect_all()

    def _code(self, name, file_path):
        return Entity.objects.create(
            project=self.project,
            name=name,
            description=f"Code {name}",
            level=0,
            type=Entity.Type.FUNCTION,
            file_path=file_path,
            start_line=1,
            end_line=2,
        )

    def _community(self, name, level, children=()):
        community = Entity.objects.create(
            project=self.project,
            name=name,
            description=f"Community {name}",
            level=level,
            type=Entity.Type.HIGHER_LEVEL_ENTITY,
        )
        community.child_entities.set(children)
        return community

    def test_entity_folder_profiles(self):
        profiles = self.project.entity_folder_profiles(2)

        self.assertEqual(
            dict(profiles[self.top_a.id]), {"pkg/db/models": 3, "pkg/forms": 1}
        )
        self.assertEqual(dict(profiles[self.top_b.id]), {"pkg/forms": 1})

    def test_community_prompt_lists_member_sizes_largest_first(self):
        profiles = self.project.entity_folder_profiles(2)

        with patch(
            "indexer.llm.LLM.summarise_community",
            new=AsyncMock(return_value=("Both", "Both tops")),
        ) as summarise_community:
            async_to_sync(self.project.parse_partition)(
                [self.top_b.id, self.top_a.id], 2, member_profiles=profiles
            )

        prompt = summarise_community.await_args.args[0]
        self.assertLess(prompt.index("Top A"), prompt.index("Top B"))
        self.assertIn("size: 4 code entities, 80% of this community", prompt)
        self.assertIn("main folders: pkg/db/models 75%, pkg/forms 25%", prompt)
        self.assertTrue(summarise_community.await_args.kwargs["is_higher_level"])
