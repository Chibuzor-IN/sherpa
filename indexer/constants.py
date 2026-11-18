from django.db import models

# Most top-level entities listed in a file node's description
FILE_NODE_ENTITY_LIMIT = 20
# Most lines the query agent reads from a file node's file
FILE_READ_LINE_LIMIT = 2000


class ReferenceTypeChoices(models.TextChoices):
    FUNCTION_CALL = "function_call"
    DECORATOR = "decorator"
    DIRECT_REFERENCE = "direct_reference"
    NESTED_ENTITY = "nested_entity"
    CLASS_VARIABLE = "class_variable"
    METACLASS_REFERENCE = "metaclass_reference"
    CLASS_INHERITANCE = "class_inheritance"
    ENTITY_REFERENCE = "entity_reference"
    FILE_MEMBERSHIP = "file_membership"
    FOLDER_MEMBERSHIP = "folder_membership"

    # Type references
    TYPE_EXTENSION = "type_extension"
