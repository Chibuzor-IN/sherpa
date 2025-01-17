import os

from django.db import models

from indexer.parser import PythonParser

class Project(models.Model):
    name = models.CharField(max_length=255)
    root_dir = models.CharField(max_length=4096)
    
    def parse_project(self):
        """
        Parse the project and generate entities.
        """
        self.parse_folder('')


    def parse_folder(self, folder_path):
        """
        Parse a folder and generate entities.
        """
        full_path = os.path.join(self.root_dir, folder_path)
        ignore_list = ["__pycache__", ".git", "migrations", "env"]
        dir_items = [item for item in os.listdir(full_path) if item not in ignore_list]

        for item in dir_items:
            item_path = os.path.join(full_path, item)
            if os.path.isdir(item_path):
                self.parse_folder(item_path)
            elif item.endswith(".py"):
                relative_path = os.path.relpath(item_path, self.root_dir)
                Entity.generate_entities_at_file_path(self, relative_path)

    def __str__(self):
        return self.name

class Entity(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    description = models.TextField()
    file_path = models.CharField(max_length=4096)
    start_line = models.IntegerField()
    end_line = models.IntegerField()
    content_hash = models.CharField(max_length=64)

    class Meta:
        verbose_name_plural = "Entities"

    class Type(models.TextChoices):
        FUNCTION = "function"
        CLASS = "class"
        # This only includes top level variables, not variables inside functions or classes.
        VARIABLE = "variable"
        IMPORT_BLOCK = "import_block"
        CODE_BLOCK = "code_block"

    type = models.CharField(max_length=20, choices=Type.choices)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.type}: {self.name} ({self.file_path}:{self.start_line}-{self.end_line})"
    
    @staticmethod
    def generate_entities_at_file_path(project, relative_file_path):
        """
        Generate entities for a given file path.
        """
        file_path = os.path.join(project.root_dir, relative_file_path)
        parser = PythonParser(file_path)
        function_entities = parser.get_functions()
        class_entities = parser.get_classes()

        functions = [Entity(
            project=project,
            name=function['name'],
            description=function['summary'],
            file_path=file_path,
            start_line=function['start_line'],
            end_line=function['end_line'],
            content_hash=hash(function['definition']),
            type=Entity.Type.FUNCTION
        ) for function in function_entities]

        classes = [Entity(
            project=project,
            name=cls['name'],
            description=cls['summary'],
            file_path=file_path,
            start_line=cls['start_line'],
            end_line=cls['end_line'],
            content_hash=hash(cls['definition']),
            type=Entity.Type.CLASS
        ) for cls in class_entities]
        
        data = []
        data.extend(functions)
        data.extend(classes)
        
        Entity.objects.bulk_create(data)