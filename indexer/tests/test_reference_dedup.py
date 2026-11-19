import os
import shutil
import tempfile
import textwrap

from unittest.mock import AsyncMock, MagicMock, patch

from asgiref.sync import async_to_sync
from django.test import TransactionTestCase

from indexer.models import (
    MAX_COMMUNITY_SUMMARY_REFERENCES,
    MAX_DESCRIBED_PAIR_REFERENCES,
    MAX_NAMED_PAIR_REFERENCES,
    Entity,
    Project,
    Reference,
    ReferenceTypeChoices,
)
from indexer.tests.utils import force_disconnect_all

NESTED_SOURCE = textwrap.dedent(
    """\
    class Outer:
        def method(self):
            def inner():
                return 1
            return inner()
    """
)


# Async calls need to see the rows created in setUp, hence TransactionTestCase.
class TestReferenceDedup(TransactionTestCase):
    def setUp(self):
        self.root_dir = tempfile.mkdtemp()
        with open(os.path.join(self.root_dir, "nested.py"), "w") as f:
            f.write(NESTED_SOURCE)
        self.project = Project.objects.create(
            name="Reference Dedup Project",
            root_dir=self.root_dir,
            language_type=Project.LanguageTypeChoices.PYTHON,
        )
        self.project.reference_finder = MagicMock()

    def tearDown(self):
        shutil.rmtree(self.root_dir)
        force_disconnect_all()

    def _entity(self, name, type_, start_line, end_line, level=0, file_path="nested.py"):
        return Entity.objects.create(
            project=self.project,
            name=name,
            type=type_,
            level=level,
            file_path=file_path,
            start_line=start_line,
            end_line=end_line,
            start_col=1,
            description=f"Description of {name}",
        )

    def _community(self, name, children, level=1):
        community = Entity.objects.create(
            project=self.project,
            name=name,
            type=Entity.Type.HIGHER_LEVEL_ENTITY,
            level=level,
            description=f"Description of {name}",
        )
        community.child_entities.set(children)
        return community

    def test_outermost_entities(self):
        outer = self._entity("Outer", Entity.Type.CLASS, 1, 5)
        method = self._entity("method", Entity.Type.FUNCTION, 2, 5)
        inner = self._entity("inner", Entity.Type.FUNCTION, 3, 4)
        other = self._entity("other", Entity.Type.FUNCTION, 1, 2, file_path="o.py")

        self.assertCountEqual(
            Project._outermost_entities([outer, method, inner, other]), [outer, other]
        )
        # A nested entity whose parent isn't in the set is its own starting point
        self.assertCountEqual(Project._outermost_entities([method, inner]), [method])

    def test_nested_references_are_created_once(self):
        outer = self._entity("Outer", Entity.Type.CLASS, 1, 5)
        method = self._entity("method", Entity.Type.FUNCTION, 2, 5)
        inner = self._entity("inner", Entity.Type.FUNCTION, 3, 4)

        with (
            patch(
                "indexer.parser.python.PythonParser.find_references",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "indexer.llm.LLM.summarise_reference_to_other_concept",
                new=AsyncMock(return_value="nested"),
            ) as summarise_reference,
        ):
            async_to_sync(self.project.generate_references)()

        pairs = list(
            Reference.objects.filter(from_entity__project=self.project).values_list(
                "from_entity_id", "to_entity_id", "type"
            )
        )
        nested = ReferenceTypeChoices.NESTED_ENTITY
        self.assertCountEqual(
            pairs, [(outer.id, method.id, nested), (method.id, inner.id, nested)]
        )
        self.assertEqual(summarise_reference.await_count, 2)

    def test_pair_summary_is_capped_and_called_once_per_neighbour(self):
        source_child = self._entity("source_child", Entity.Type.FUNCTION, 1, 2)
        target_children = [
            self._entity(f"target_{i}", Entity.Type.FUNCTION, 1, 2, file_path=f"t{i}.py")
            for i in range(MAX_DESCRIBED_PAIR_REFERENCES + MAX_NAMED_PAIR_REFERENCES + 20)
        ]
        references = [
            Reference(
                from_entity=source_child,
                to_entity=target,
                type=ReferenceTypeChoices.FUNCTION_CALL,
                description=f"calls {target.name}",
            )
            for target in target_children
        ]
        Reference.bulk_create_with_weights(references)
        source = self._community("Source", [source_child])
        self._community("Target", target_children)

        with patch(
            "indexer.llm.LLM.summarise_reference_list_between_concepts",
            new=AsyncMock(return_value="related"),
        ) as summarise_pair:
            created = async_to_sync(source.generate_references_for_higher_level_entity)()

        # One call per neighbouring community, not one per child it links to
        summarise_pair.assert_awaited_once()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].weight, sum(r.weight for r in references))

        serialized = summarise_pair.await_args.args[2]
        described = [r for r in serialized if "description" in r]
        named = [r for r in serialized if "to_entity" in r and "description" not in r]
        self.assertEqual(len(described), MAX_DESCRIBED_PAIR_REFERENCES)
        self.assertEqual(len(named), MAX_NAMED_PAIR_REFERENCES)
        self.assertEqual(serialized[-1], {"omitted_references": 20})

    def test_community_summary_reference_text_is_capped(self):
        members = [
            self._entity(f"member_{i}", Entity.Type.FUNCTION, 1, 2, file_path=f"m{i}.py")
            for i in range(20)
        ]
        Reference.bulk_create_with_weights(
            Reference(
                from_entity=a,
                to_entity=b,
                type=ReferenceTypeChoices.FUNCTION_CALL,
                description="REFDESC",
            )
            for a in members
            for b in members
            if a != b
        )

        with patch(
            "indexer.llm.LLM.summarise_community",
            new=AsyncMock(return_value=("Members", "All members")),
        ) as summarise_community:
            async_to_sync(self.project.parse_partition)([m.id for m in members], 1)

        prompt = summarise_community.await_args.args[0]
        self.assertEqual(prompt.count("REFDESC"), MAX_COMMUNITY_SUMMARY_REFERENCES)
