from django.test import TestCase

from indexer.constants import ReferenceTypeChoices
from indexer.models import Entity, Project, Reference


class TestFolderNodes(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Folder Nodes Project",
            root_dir="/tmp/folder_nodes_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

    def _file_node(self, file_path):
        return Entity.objects.create(
            project=self.project,
            name=file_path,
            file_path=file_path,
            description=f"File {file_path}",
            level=1,
            type=Entity.Type.FILE,
        )

    def test_create_folder_nodes(self):
        for file_path in [
            "manage.py",
            "todo/models.py",
            "todo/views.py",
            "todo/api/urls.py",
        ]:
            self._file_node(file_path)
        helper = Entity.objects.create(
            project=self.project,
            name="helper",
            type=Entity.Type.FUNCTION,
            file_path="todo/models.py",
            start_line=1,
            end_line=3,
            start_col=1,
            description="Description of helper",
        )

        self.project.create_folder_nodes()
        self.project.create_folder_nodes()

        folder_nodes = Entity.objects.filter(
            project=self.project, type=Entity.Type.FOLDER
        )
        self.assertEqual(folder_nodes.count(), 2)
        self.assertTrue(all(node.level == 1 for node in folder_nodes))
        descriptions = dict(folder_nodes.values_list("name", "description"))
        self.assertEqual(
            descriptions,
            {
                "todo": "Folder todo, which contains the files models.py, views.py "
                "and the folders api",
                "todo/api": "Folder todo/api, which contains the files urls.py",
            },
        )

        references = Reference.objects.filter(
            from_entity__project=self.project,
            type=ReferenceTypeChoices.FOLDER_MEMBERSHIP,
        )
        self.assertEqual(
            sorted(references.values_list("from_entity__name", "to_entity__name")),
            sorted(
                [
                    ("todo/models.py", "todo"),
                    ("todo/views.py", "todo"),
                    ("todo/api/urls.py", "todo/api"),
                    ("todo/api", "todo"),
                ]
            ),
        )
        self.assertTrue(all(reference.weight == 1 for reference in references))

        self.assertEqual(
            list(Entity.get_top_level_entities(self.project)), [helper]
        )
        self.assertFalse(
            Entity.get_top_level_entities_in_file(self.project, "todo").exists()
        )
