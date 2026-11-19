import json

from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from indexer.constants import ReferenceTypeChoices
from indexer.model_utils.graph_export import serialize_graph
from indexer.models import Entity, Project, Reference


class TestGraphExport(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Graph Export Project",
            root_dir="/tmp/graph_export_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

        self.helper = self._entity("helper", Entity.Type.FUNCTION, "other.py", 1, 3)
        self.top_func = self._entity(
            "top_level_func", Entity.Type.FUNCTION, "update_test.py", 1, 2
        )
        self.test_class = self._entity(
            "Test", Entity.Type.CLASS, "update_test.py", 4, 8
        )
        self.init_method = self._entity(
            "__init__", Entity.Type.FUNCTION, "update_test.py", 5, 6
        )

        self.l1_helper = self._community("helper", 1, [self.helper])
        self.l1_top_func = self._community("Top func", 1, [self.top_func])
        self.l1_test_class = self._community(
            "Test class", 1, [self.test_class, self.init_method]
        )
        self.file_node = Entity.objects.create(
            project=self.project,
            name="update_test.py",
            file_path="update_test.py",
            description="File update_test.py, which defines top_level_func, Test",
            level=1,
            type=Entity.Type.FILE,
        )

        self.l2_helper = self._community("helper", 2, [self.l1_helper])
        self.l2_code = self._community(
            "Code", 2, [self.l1_top_func, self.l1_test_class, self.file_node]
        )

        self.l3_helper = self._community("helper", 3, [self.l2_helper])
        self.l3_everything = self._community("Everything", 3, [self.l2_code])

        self.function_call = self._reference(
            self.top_func, self.helper, ReferenceTypeChoices.FUNCTION_CALL
        )
        self.file_membership = self._reference(
            self.file_node, self.l1_test_class, ReferenceTypeChoices.FILE_MEMBERSHIP
        )
        self.l1_reference = self._reference(
            self.l1_top_func, self.l1_helper, ReferenceTypeChoices.ENTITY_REFERENCE
        )
        self.l2_reference = self._reference(
            self.l2_code, self.l2_helper, ReferenceTypeChoices.ENTITY_REFERENCE
        )
        self.l3_reference = self._reference(
            self.l3_everything, self.l3_helper, ReferenceTypeChoices.ENTITY_REFERENCE
        )

    def _entity(self, name, type_, file_path, start_line, end_line):
        return Entity.objects.create(
            project=self.project,
            name=name,
            type=type_,
            file_path=file_path,
            start_line=start_line,
            end_line=end_line,
            start_col=1,
            description=f"Description of {name}",
        )

    def _community(self, name, level, children):
        community = Entity.objects.create(
            project=self.project,
            name=name,
            description=f"Community {name}",
            level=level,
            type=Entity.Type.HIGHER_LEVEL_ENTITY,
        )
        community.child_entities.set(children)
        return community

    def _reference(self, from_entity, to_entity, type_):
        return Reference.objects.create(
            from_entity=from_entity,
            to_entity=to_entity,
            type=type_,
            description=f"{from_entity.name} to {to_entity.name}",
        )

    def test_serialize_graph_collapses_pass_through_chains(self):
        graph = serialize_graph(self.project)
        self.assertEqual(set(graph.keys()), {"nodes", "edges"})

        expected_nodes = {
            self.helper,
            self.top_func,
            self.test_class,
            self.init_method,
            self.l1_top_func,
            self.l1_test_class,
            self.file_node,
            self.l3_helper,
            self.l3_everything,
        }
        self.assertEqual(
            set(graph["nodes"].keys()), {str(node.id) for node in expected_nodes}
        )

        contains_pairs = {
            (edge["source"], edge["target"])
            for edge in graph["edges"].values()
            if edge["type"] == "contains"
        }
        expected_contains = {
            (self.l3_helper, self.helper),
            (self.l3_everything, self.l1_top_func),
            (self.l3_everything, self.l1_test_class),
            (self.l3_everything, self.file_node),
            (self.l1_test_class, self.test_class),
            (self.l1_test_class, self.init_method),
            (self.l1_top_func, self.top_func),
        }
        self.assertEqual(
            contains_pairs,
            {(str(parent.id), str(child.id)) for parent, child in expected_contains},
        )

        reference_keys = {
            key for key, edge in graph["edges"].items() if edge["type"] != "contains"
        }
        self.assertEqual(
            reference_keys,
            {
                str(self.function_call.id),
                str(self.file_membership.id),
                str(self.l3_reference.id),
            },
        )

        self.assertEqual(
            graph["nodes"][str(self.helper.id)],
            {
                "name": "helper",
                "description": "Description of helper",
                "type": "function",
                "level": 0,
            },
        )
        self.assertEqual(
            graph["edges"][f"contains-{self.l3_helper.id}-{self.helper.id}"],
            {
                "source": str(self.l3_helper.id),
                "target": str(self.helper.id),
                "type": "contains",
                "description": None,
            },
        )

        for edge in graph["edges"].values():
            self.assertIn(edge["source"], graph["nodes"])
            self.assertIn(edge["target"], graph["nodes"])

    def test_export_graph_command(self):
        out = StringIO()
        call_command("export_graph", str(self.project.id), stdout=out)
        self.assertEqual(json.loads(out.getvalue()), serialize_graph(self.project))

        with self.assertRaises(CommandError):
            call_command("export_graph", "999999")
