from django.test import TestCase

from indexer.models import Entity, Project


class TestRootNode(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Root Node Project",
            root_dir="/tmp/root_node_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

    def _community(self, name, level):
        return Entity.objects.create(
            project=self.project,
            name=name,
            description=f"Community {name}",
            level=level,
            type=Entity.Type.HIGHER_LEVEL_ENTITY,
        )

    def test_root_contains_every_top_level_entity(self):
        self._community("Lower", 1)
        top_a = self._community("Top A", 2)
        top_b = self._community("Top B", 2)

        self.project.create_root_node(2)
        self.project.create_root_node(2)

        roots = Entity.objects.filter(project=self.project, type=Entity.Type.ROOT)
        self.assertEqual(roots.count(), 1)
        root = roots.get()
        self.assertEqual(root.name, "Root Node Project")
        self.assertIsNone(root.description)
        self.assertEqual(root.level, 3)
        self.assertEqual(set(root.child_entity_ids), {top_a.id, top_b.id})
