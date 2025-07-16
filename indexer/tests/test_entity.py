from django.test import TestCase

from indexer.models import Project, Entity


class EntityTestCase(TestCase):
    # Reference source code for Entities to be setUp for testing.
    """
    TOP_LEVEL_VAR_1 = 1
    TOP_LEVEL_VAR_2 = 2
    TOP_LEVEL_VAR_3 = 3

    def top_level_func():
        print("This is a top-level function. ", TOP_LEVEL_VAR_1)

    class Test():
      def __init__(self):
          self.name = "Test Entity"
          self.description = "This is a test entity for unit testing purposes."
          self.attributes = {"key1": "value1", "key2": "value2"}
          self.related_entities = []

      def host_func(self):
          def nested_func():
              def nested_nested_func():
                  print("This is a nested function inside a host function.")
    """

    def setUp(self):
        self.file_path = "test_entity.py"
        # Create a dummy project for the test entities
        self.project = Project.objects.create(
            name="Test Project",
            root_dir="/tmp/test_project",
            language_type=Project.LanguageTypeChoices.PYTHON,
        )
        entities = [
            Entity(
                project=self.project,
                name="TOP_LEVEL_VAR_1",
                type=Entity.Type.VARIABLE,
                level=0,
                file_path=self.file_path,
                start_line=1,
                end_line=1,
                start_col=0,
            ),
            Entity(
                project=self.project,
                name="TOP_LEVEL_VAR_2",
                type=Entity.Type.VARIABLE,
                level=0,
                file_path=self.file_path,
                start_line=2,
                end_line=2,
                start_col=0,
            ),
            Entity(
                project=self.project,
                name="TOP_LEVEL_VAR_3",
                type=Entity.Type.VARIABLE,
                level=0,
                file_path=self.file_path,
                start_line=3,
                end_line=3,
                start_col=0,
            ),
            Entity(
                project=self.project,
                name="top_level_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=5,
                end_line=6,
                start_col=0,
            ),
            Entity(
                project=self.project,
                name="Test",
                type=Entity.Type.CLASS,
                level=0,
                file_path=self.file_path,
                start_line=8,
                end_line=18,
                start_col=0,
            ),
            Entity(
                project=self.project,
                name="__init__",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=9,
                end_line=13,
                start_col=2,
            ),
            Entity(
                project=self.project,
                name="host_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=15,
                end_line=18,
                start_col=2,
            ),
            Entity(
                project=self.project,
                name="nested_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=16,
                end_line=18,
                start_col=4,
            ),
            Entity(
                project=self.project,
                name="nested_nested_func",
                type=Entity.Type.FUNCTION,
                level=0,
                file_path=self.file_path,
                start_line=17,
                end_line=18,
                start_col=6,
            ),
        ]
        created = Entity.objects.bulk_create(entities)
        (
            self.var1,
            self.var2,
            self.var3,
            self.top_func,
            self.test_class,
            self.init_method,
            self.host_func,
            self.nested_func,
            self.nested_nested_func,
        ) = created

    def test_all_nested_entities(self):
        class_nested_entities = self.test_class.all_nested_entities
        self.assertEqual(
            len(class_nested_entities),
            4,
            "Should find 4 nested entities in the Test class",
        )
        self.assertTrue(
            self.init_method in class_nested_entities,
            "Should find __init__ method in nested entities",
        )
        self.assertTrue(
            self.host_func in class_nested_entities,
            "Should find host_func in nested entities",
        )
        self.assertTrue(
            self.nested_func in class_nested_entities,
            "Should find nested_func in nested entities",
        )
        self.assertTrue(
            self.nested_nested_func in class_nested_entities,
            "Should find nested_nested_func in nested entities",
        )

    def test_top_level_entities(self):
        top_level_class_entities = self.test_class.top_level_nested_entities
        self.assertEqual(
            len(top_level_class_entities),
            2,
            "Should find 2 top-level entities in the project",
        )
        self.assertTrue(
            self.init_method in top_level_class_entities,
            "Should find __init__ method in top-level entities",
        )
        self.assertTrue(
            self.host_func in top_level_class_entities,
            "Should find host_func in top-level entities",
        )

        top_level_host_func_entities = self.host_func.top_level_nested_entities
        self.assertEqual(
            len(top_level_host_func_entities),
            1,
            "Should find 1 top-level entity in host_func",
        )
        self.assertTrue(
            self.nested_func in top_level_host_func_entities,
            "Should find nested_func in top-level entities of host_func",
        )

        init_method_top_level_entities = self.init_method.top_level_nested_entities
        self.assertEqual(
            len(init_method_top_level_entities),
            0,
            "Should find no top-level entities in __init__ method",
        )

    def test_get_top_level_entities_in_file(self):
        top_level_entities = Entity.get_top_level_entities_in_file(
            self.project, self.file_path
        )
        self.assertEqual(
            len(top_level_entities),
            5,
            "Should find 5 top-level entities in the project",
        )
        self.assertTrue(
            self.var1 in top_level_entities,
            "Should find TOP_LEVEL_VAR_1 in top-level entities",
        )
        self.assertTrue(
            self.var2 in top_level_entities,
            "Should find TOP_LEVEL_VAR_2 in top-level entities",
        )
        self.assertTrue(
            self.var3 in top_level_entities,
            "Should find TOP_LEVEL_VAR_3 in top-level entities",
        )
        self.assertTrue(
            self.top_func in top_level_entities,
            "Should find top_level_func in top-level entities",
        )
        self.assertTrue(
            self.test_class in top_level_entities,
            "Should find Test class in top-level entities",
        )

    def tearDown(self):
        self.project.delete()
