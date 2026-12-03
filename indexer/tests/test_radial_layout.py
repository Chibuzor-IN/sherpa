import math

from django.test import TestCase

from indexer.model_utils.radial_layout import radial_layout
from indexer.models import Entity, Project


def _angle(node):
    # Layout angles run clockwise from the top, from pi/2 down to pi/2 - 2pi.
    # y is flipped for the screen, so undo that and unwrap into the same range.
    angle = math.atan2(-node["y"], node["x"])
    return angle if angle <= math.pi / 2 else angle - 2 * math.pi


class TestRadialLayout(TestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Radial Layout Project",
            root_dir="/tmp/radial_layout_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

        def functions(prefix, count):
            return [
                Entity.objects.create(
                    project=self.project,
                    name=f"{prefix}_{i}",
                    type=Entity.Type.FUNCTION,
                    file_path=f"{prefix}.py",
                    start_line=i * 10 + 1,
                    end_line=i * 10 + 5,
                    start_col=1,
                    description=f"Description of {prefix}_{i}",
                )
                for i in range(count)
            ]

        # Indexing (3 L2s, 9 functions) is bigger than Query (2 L2s, 5 functions)
        self.parse = self._community("Parse", 2, functions("parse", 4))
        self.rollup = self._community("Rollup", 2, functions("rollup", 3))
        self.references = self._community("References", 2, functions("refs", 2))
        self.agent = self._community("Agent", 2, functions("agent", 3))
        self.tools = self._community("Tools", 2, functions("tools", 2))
        self.indexing = self._community(
            "Indexing", 3, [self.parse, self.rollup, self.references]
        )
        self.query = self._community("Query", 3, [self.agent, self.tools])
        self.root = Entity.objects.create(
            project=self.project,
            name="Sherpa",
            description="The whole project",
            level=4,
            type=Entity.Type.ROOT,
        )
        self.root.child_entities.set([self.indexing, self.query])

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

    def _l2_functions(self, l2):
        return set(l2.child_entities.values_list("id", flat=True))

    def test_radial_layout_groups_and_positions(self):
        layout = radial_layout(self.project)
        nodes = {node["id"]: node for node in layout["nodes"]}
        l2s = (self.parse, self.rollup, self.references, self.agent, self.tools)

        self.assertEqual(layout["centre"], self.root.id)
        self.assertEqual([item["id"] for item in layout["breadcrumb"]], [self.root.id])

        # Small enough to draw everything
        self.assertEqual(layout["node_total"], 22)
        self.assertEqual(layout["node_shown"], 22)
        self.assertEqual(layout["share"], 1.0)
        self.assertTrue(all(node["hidden_children"] == 0 for node in layout["nodes"]))
        self.assertEqual(nodes[self.root.id]["leaf_count"], 14)

        # Indexing is split, then splitting stops at four groups
        self.assertEqual(
            [group["node"] for group in layout["groups"]],
            [self.query.id, self.parse.id, self.rollup.id, self.references.id],
        )
        self.assertEqual([group["index"] for group in layout["groups"]], [0, 1, 2, 3])
        self.assertIsNone(layout["other"])
        self.assertIsNone(nodes[self.root.id]["group"])
        self.assertIsNone(nodes[self.indexing.id]["group"])
        self.assertFalse(nodes[self.indexing.id]["other"])
        query_group = nodes[self.query.id]["group"]
        for l2 in (self.agent, self.tools):
            self.assertEqual(nodes[l2.id]["group"], query_group)
            for function_id in self._l2_functions(l2):
                self.assertEqual(nodes[function_id]["group"], query_group)
        for l2 in (self.parse, self.rollup, self.references):
            for function_id in self._l2_functions(l2):
                self.assertEqual(nodes[function_id]["group"], nodes[l2.id]["group"])

        def distance(node_id):
            return math.hypot(nodes[node_id]["x"], nodes[node_id]["y"])

        self.assertAlmostEqual(distance(self.root.id), 0.0, places=3)
        for l3 in (self.indexing, self.query):
            self.assertAlmostEqual(distance(l3.id), 0.36, places=3)
        for l2 in l2s:
            self.assertAlmostEqual(distance(l2.id), 0.72, places=3)
            function_ids = self._l2_functions(l2)
            for function_id in function_ids:
                self.assertAlmostEqual(distance(function_id), 0.92, places=3)
            mean = sum(_angle(nodes[f]) for f in function_ids) / len(function_ids)
            self.assertAlmostEqual(_angle(nodes[l2.id]), mean, places=3)

    def test_radial_layout_scales_children_and_recentres(self):
        layout = radial_layout(self.project, max_nodes=15)
        nodes = {node["id"]: node for node in layout["nodes"]}
        self.assertLessEqual(layout["node_shown"], 15)
        self.assertEqual(layout["node_total"], 22)
        self.assertLess(layout["share"], 1.0)
        self.assertEqual(radial_layout(self.project, max_nodes=15), layout)

        # Everything down to the groups is drawn, and every group stays in
        for node_id in (self.root.id, self.indexing.id, self.query.id, self.parse.id, self.rollup.id, self.references.id):
            self.assertIn(node_id, nodes)
        for node in layout["nodes"]:
            if node["id"] != layout["centre"]:
                self.assertIn(node["parent"], nodes)

        # Parse keeps half its functions (the first two by name, as all tie on size)
        self.assertEqual(nodes[self.parse.id]["hidden_children"], 2)
        self.assertEqual(
            sorted(n["name"] for n in layout["nodes"] if n["parent"] == self.parse.id),
            ["parse_0", "parse_1"],
        )
        # Query keeps its bigger L2 first
        self.assertIn(self.agent.id, nodes)

        # The centre always draws all its children
        parse = radial_layout(self.project, centre_id=self.parse.id, max_nodes=2)
        self.assertEqual(
            {node["id"] for node in parse["nodes"] if node["is_leaf"]},
            self._l2_functions(self.parse),
        )
        self.assertEqual(
            [item["id"] for item in parse["breadcrumb"]],
            [self.root.id, self.indexing.id, self.parse.id],
        )

        function_id = next(iter(self._l2_functions(self.parse)))
        with self.assertRaises(Entity.DoesNotExist):
            radial_layout(self.project, centre_id=function_id)
