from django.test import TestCase

from indexer.constants import ReferenceTypeChoices
from indexer.models import Entity, Project, Reference


class TestFileNodes(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="File Nodes Project",
            root_dir="/tmp/file_nodes_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

    def _entity(self, name, type_, file_path, start_line, end_line, **kwargs):
        return Entity.objects.create(
            project=self.project,
            name=name,
            type=type_,
            file_path=file_path,
            start_line=start_line,
            end_line=end_line,
            start_col=1,
            description=f"Description of {name}",
            description_summary=f"Summary of {name}",
            **kwargs,
        )

    def _community(self, name, children):
        community = Entity.objects.create(
            project=self.project,
            name=name,
            description=f"Community {name}",
            description_summary=f"Community {name}",
            level=1,
            type=Entity.Type.HIGHER_LEVEL_ENTITY,
        )
        community.child_entities.set(children)
        return community

    def test_create_file_nodes(self):
        top_func = self._entity(
            "top_level_func", Entity.Type.FUNCTION, "update_test.py", 1, 2
        )
        test_class = self._entity("Test", Entity.Type.CLASS, "update_test.py", 4, 8)
        init_method = self._entity(
            "__init__", Entity.Type.FUNCTION, "update_test.py", 5, 6
        )
        helper = self._entity("helper", Entity.Type.FUNCTION, "other.py", 1, 3)

        top_func_community = self._community("Top func", [top_func])
        test_community = self._community("Test class", [test_class, init_method])
        helper_community = self._community("Helper", [helper])

        self.project.create_file_nodes()
        self.project.create_file_nodes()

        file_nodes = Entity.objects.filter(project=self.project, type=Entity.Type.FILE)
        self.assertEqual(file_nodes.count(), 2)
        self.assertTrue(all(node.level == 1 for node in file_nodes))
        self.assertEqual(
            set(file_nodes.values_list("name", flat=True)),
            {"update_test.py", "other.py"},
        )

        update_test_node = file_nodes.get(name="update_test.py")
        other_node = file_nodes.get(name="other.py")
        self.assertIn("function top_level_func", update_test_node.description)
        self.assertIn("class Test", update_test_node.description)
        self.assertNotIn("__init__", update_test_node.description)

        memberships = Reference.objects.filter(
            type=ReferenceTypeChoices.FILE_MEMBERSHIP
        )
        self.assertEqual(memberships.count(), 3)
        self.assertEqual(
            set(memberships.values_list("from_entity_id", "to_entity_id")),
            {
                (top_func_community.id, update_test_node.id),
                (test_community.id, update_test_node.id),
                (helper_community.id, other_node.id),
            },
        )
        self.assertTrue(all(reference.weight == 1 for reference in memberships))

    def test_reference_weights(self):
        caller = self._entity("caller", Entity.Type.FUNCTION, "a.py", 1, 2)
        callee = self._entity("callee", Entity.Type.FUNCTION, "a.py", 4, 5)

        nested, call = Reference.bulk_create_with_weights(
            [
                Reference(
                    from_entity=caller,
                    to_entity=callee,
                    type=ReferenceTypeChoices.NESTED_ENTITY,
                ),
                Reference(
                    from_entity=caller,
                    to_entity=callee,
                    type=ReferenceTypeChoices.FUNCTION_CALL,
                ),
            ]
        )
        nested.refresh_from_db()
        call.refresh_from_db()
        self.assertEqual(nested.weight, 10)
        self.assertEqual(call.weight, 2)

        entity_reference = Reference(
            from_entity=caller,
            to_entity=callee,
            type=ReferenceTypeChoices.ENTITY_REFERENCE,
            weight=7,
        )
        entity_reference.save()
        entity_reference.refresh_from_db()
        self.assertEqual(entity_reference.weight, 7)
