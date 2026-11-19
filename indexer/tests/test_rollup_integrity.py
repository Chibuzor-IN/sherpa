from collections import Counter

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase

from indexer.constants import ReferenceTypeChoices
from indexer.models import Entity, Project, Reference
from indexer.tests.utils import force_disconnect_all, parsing_mocks


# Async calls need to see the rows created in the test, hence TransactionTestCase.
class TestRollupIntegrity(TransactionTestCase):
    def setUp(self):
        self.project = Project.objects.create(
            name="Rollup Integrity Project",
            root_dir="/tmp/rollup_integrity_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )

    def tearDown(self):
        force_disconnect_all()

    def _entity(self, name, type_, file_path, start_line, end_line, **kwargs):
        return Entity.objects.create(
            project=self.project,
            name=name,
            type=type_,
            file_path=file_path,
            start_line=start_line,
            end_line=end_line,
            start_col=1,
            description=kwargs.pop("description", f"Description of {name}"),
            **kwargs,
        )

    def test_level_to_graph_keeps_each_weight_on_its_edge(self):
        nodes = [
            Entity.objects.create(
                project=self.project,
                name=f"node_{i}",
                description=f"Community {i}",
                level=1,
                type=Entity.Type.HIGHER_LEVEL_ENTITY,
            )
            for i in range(40)
        ]
        expected = {}
        references = []
        weight = 1
        for i, source in enumerate(nodes):
            for target in nodes[i + 1 : i + 4]:
                references.append(
                    Reference(
                        from_entity=source,
                        to_entity=target,
                        type=ReferenceTypeChoices.ENTITY_REFERENCE,
                        weight=weight,
                    )
                )
                expected[(source.id, target.id)] = weight
                weight += 1
        Reference.objects.bulk_create(references)

        level_data = self.project.level_to_graph(1)
        graph = level_data["graph"]
        index_to_entity_id = level_data["index_to_entity_id_map"]
        actual = {
            (index_to_entity_id[a], index_to_entity_id[b]): w
            for (a, b), w in zip(graph.get_edgelist(), graph.es["weight"])
        }
        self.assertEqual(actual, expected)
        self.assertEqual(
            level_data["labels"],
            [f"node_{i}" for i in range(40)],
        )

    def test_partitions_with_the_same_summary_stay_separate(self):
        # Two single-entity partitions copy their child's name and description,
        # so both come out as "register" with the same description.
        first = self._entity(
            "register", Entity.Type.VARIABLE, "a.py", 1, 1, description="Library"
        )
        second = self._entity(
            "register", Entity.Type.VARIABLE, "b.py", 1, 1, description="Library"
        )

        one = async_to_sync(self.project.parse_partition)([first.id], 0)
        two = async_to_sync(self.project.parse_partition)([second.id], 0)

        self.assertNotEqual(one.id, two.id)
        self.assertEqual(list(one.child_entities.all()), [first])
        self.assertEqual(list(two.child_entities.all()), [second])

    def test_variables_belong_only_to_their_file_group(self):
        variables = [
            self._entity("DATE_FORMAT", Entity.Type.VARIABLE, "formats.py", 1, 1),
            self._entity("TIME_FORMAT", Entity.Type.VARIABLE, "formats.py", 2, 2),
            self._entity("LONE_SETTING", Entity.Type.VARIABLE, "single.py", 1, 1),
        ]
        function = self._entity("get_format", Entity.Type.FUNCTION, "formats.py", 4, 6)

        with parsing_mocks({}, {}):
            async_to_sync(self.project.nesting_wise_rollup)()

        through = Entity.child_entities.through
        parents = Counter(
            through.objects.filter(
                from_entity__project=self.project, from_entity__level=1
            ).values_list("to_entity_id", flat=True)
        )
        for entity in variables + [function]:
            self.assertEqual(parents[entity.id], 1, entity.name)

        level_one = Entity.objects.filter(project=self.project, level=1)
        self.assertEqual(level_one.count(), 3)
        group = level_one.get(child_entities=variables[0])
        self.assertEqual(
            set(group.child_entities.values_list("id", flat=True)),
            {variables[0].id, variables[1].id},
        )
