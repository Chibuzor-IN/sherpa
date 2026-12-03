from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase

from indexer.models import Entity, Project
from indexer.tests.utils import force_disconnect_all


# create_root_node and parse_partition are async, so this uses a
# TransactionTestCase so the async calls see the rows created in setUp.
class TestRootNode(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Root Node Project",
            root_dir="/tmp/root_node_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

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

    def _two_level_tree(self):
        # Top A covers three db functions and one forms function, Top B one forms function
        db = [self._code(f"db_{i}", f"pkg/db/models/m{i}.py") for i in range(3)]
        forms = [self._code(f"forms_{i}", f"pkg/forms/f{i}.py") for i in range(2)]
        low_a = self._community("Low A", 1, db + forms[:1])
        low_b = self._community("Low B", 1, forms[1:])
        top_a = self._community("Top A", 2, [low_a])
        top_b = self._community("Top B", 2, [low_b])
        return top_a, top_b

    def test_root_contains_every_top_level_entity(self):
        self._community("Lower", 1)
        top_a = self._community("Top A", 2)
        top_b = self._community("Top B", 2)

        with patch(
            "indexer.llm.LLM.summarise_project",
            new=AsyncMock(return_value="An overview"),
        ):
            async_to_sync(self.project.create_root_node)(2)
            async_to_sync(self.project.create_root_node)(2)

        roots = Entity.objects.filter(project=self.project, type=Entity.Type.ROOT)
        self.assertEqual(roots.count(), 1)
        root = roots.get()
        self.assertEqual(root.name, "Root Node Project")
        self.assertEqual(root.description, "An overview")
        self.assertEqual(root.level, 3)
        self.assertEqual(set(root.child_entity_ids), {top_a.id, top_b.id})

    def test_single_top_community_becomes_the_root(self):
        low_a = self._community("Low A", 1, [self._code("a", "pkg/db/a.py")])
        low_b = self._community("Low B", 1, [self._code("b", "pkg/forms/b.py")])
        everything = self._community("Everything", 2, [low_a, low_b])

        with patch(
            "indexer.llm.LLM.summarise_project",
            new=AsyncMock(return_value="An overview"),
        ) as summarise_project:
            async_to_sync(self.project.create_root_node)(2)
            async_to_sync(self.project.create_root_node)(2)

        roots = Entity.objects.filter(project=self.project, type=Entity.Type.ROOT)
        self.assertEqual(list(roots.values_list("id", flat=True)), [everything.id])
        root = roots.get()
        self.assertEqual(root.name, "Root Node Project")
        self.assertEqual(root.description, "An overview")
        self.assertEqual(root.level, 2)
        self.assertEqual(set(root.child_entity_ids), {low_a.id, low_b.id})
        self.assertFalse(
            Entity.objects.filter(project=self.project, level=3).exists()
        )
        # The overview describes the promoted node's children, not the node
        areas = summarise_project.await_args.args[1]
        self.assertIn("Low A", areas)
        self.assertIn("Low B", areas)
        self.assertNotIn("Everything", areas)

    def test_single_level_one_entity_is_not_promoted(self):
        only = self._community("Only", 1, [self._code("a", "pkg/a.py")])

        with patch(
            "indexer.llm.LLM.summarise_project",
            new=AsyncMock(return_value="An overview"),
        ):
            async_to_sync(self.project.create_root_node)(1)

        root = Entity.objects.get(project=self.project, type=Entity.Type.ROOT)
        self.assertEqual(root.level, 2)
        self.assertEqual(root.child_entity_ids, [only.id])
        only.refresh_from_db()
        self.assertEqual(only.type, Entity.Type.HIGHER_LEVEL_ENTITY)

    def test_root_summary_ranks_areas_by_size(self):
        top_a, top_b = self._two_level_tree()

        with patch(
            "indexer.llm.LLM.summarise_project",
            new=AsyncMock(return_value="An overview"),
        ) as summarise_project:
            async_to_sync(self.project.create_root_node)(2)

        project_name, areas = summarise_project.await_args.args
        self.assertEqual(project_name, "Root Node Project")
        self.assertLess(areas.index("Top A"), areas.index("Top B"))
        self.assertIn("size: 4 code entities, 80% of the project", areas)
        self.assertIn("main folders: pkg/db/models 75%, pkg/forms 25%", areas)
