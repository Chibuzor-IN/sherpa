from django.db import models

class Entity(models.Model):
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
        VARIABLE = "variable"
        IMPORT_BLOCK = "import_block"
        CODE_BLOCK = "code_block"

    type = models.CharField(max_length=20, choices=Type.choices)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.type}: {self.name} ({self.file_path}:{self.start_line}-{self.end_line})"
    
    @staticmethod
    def generate_entities_at_file_path(file_path):
        """
        Generate entities for a given file path.
        """
        pass
    